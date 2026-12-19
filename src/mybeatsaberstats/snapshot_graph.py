from __future__ import annotations

from dataclasses import dataclass
from datetime import date, datetime, timezone, timedelta
from pathlib import Path
from typing import List, Optional, Tuple

from PySide6.QtCore import QDate, QRect, QSize, Qt
from PySide6.QtGui import QColor, QFont, QPainter, QPen
from PySide6.QtWidgets import (
    QAbstractItemView,
    QColorDialog,
    QComboBox,
    QDateEdit,
    QDialog,
    QHBoxLayout,
    QLabel,
    QListWidget,
    QListWidgetItem,
    QListView,
    QPushButton,
    QVBoxLayout,
    QWidget,
)

from .tooltips import GRAPH_TITLE, make_label, set_text, set_tooltip, set_window_title, term
from .snapshot import Snapshot, BASE_DIR
from .fileio import atomic_write_text


@dataclass
class _MetricDef:
    key: str
    label: str
    is_int: bool = False


# ★別統計のグラフ項目。(key の種類, 表示名, 整数か)。
# Stats 画面の★別の表の列（Maps 以外）と同じ並び。Maps はランク譜面の数でプレイヤーの記録ではないので入れない。
_STAR_METRIC_KINDS: List[Tuple[str, str, bool]] = [
    ("clear_count", "Clear Count", True),
    ("clear_rate", "Clear Rate (%)", False),
    ("fc_count", "FC Count", True),
    ("fc_rate", "FC Rate (%)", False),
    ("avg_acc", "Avg ACC", False),
    ("nf_count", "NF Count", True),
    ("ss_count", "SS Count", True),
    ("na_count", "NA Count", True),
    ("pp", "PP", False),
    ("spp", "SPP", False),
]
# BeatLeader だけが持つ★別の項目（ScoreSaber 側は常に None）
_STAR_METRIC_KINDS_BL_ONLY: List[Tuple[str, str, bool]] = [
    ("avg_acc_left", "Avg ACC Left", False),
    ("avg_acc_right", "Avg ACC Right", False),
]


def _star_stat_value(s, kind: str) -> Optional[float]:
    """StarClearStat から種類 kind の値を取り出す。未集計（None）は None を返し、グラフの点にしない。"""

    if kind == "clear_rate":
        value = s.clear_rate
        return None if value is None else float(value) * 100.0  # 0-1 → 0-100(%)
    if kind == "fc_rate":
        # Stats 画面の FC Rate と同じく、クリア数に対する FC 数の割合
        if s.fc_count is None or not s.clear_count:
            return None
        return float(s.fc_count) / float(s.clear_count) * 100.0
    attr = {
        "clear_count": "clear_count",
        "fc_count": "fc_count",
        "avg_acc": "average_acc",
        "nf_count": "nf_count",
        "ss_count": "ss_count",
        "na_count": "na_count",
        "pp": "pp_contribution",
        "spp": "pp_solo",
        "avg_acc_left": "avg_acc_left",
        "avg_acc_right": "avg_acc_right",
    }.get(kind)
    if attr is None:
        return None
    value = getattr(s, attr, None)
    if value is None:
        return None
    try:
        return float(value)
    except (TypeError, ValueError):
        return None


def _get_star_metric_value(snap: Snapshot, key: str, service: str) -> Optional[float]:
    """key 形式 "star_{ss|bl}_{star}_{kind}" の★別統計をグラフ用に取り出す。"""

    stats = snap.star_stats if service == "ss" else snap.beatleader_star_stats
    if not stats:
        return None

    parts = key.split("_")
    if len(parts) < 4 or parts[0] != "star" or parts[1] != service:
        return None

    try:
        star = int(parts[2])
    except ValueError:
        return None

    kind = "_".join(parts[3:])
    for s in stats:
        if s.star == star:
            return _star_stat_value(s, kind)
    return None


def _get_ss_star_metric_value(snap: Snapshot, key: str) -> Optional[float]:
    """ScoreSaber 側 Stats の★別統計をグラフ用に取り出す（key: "star_ss_{star}_{kind}"）。"""

    return _get_star_metric_value(snap, key, "ss")


def _get_bl_star_metric_value(snap: Snapshot, key: str) -> Optional[float]:
    """BeatLeader 側 Stats の★別統計をグラフ用に取り出す（key: "star_bl_{star}_{kind}"）。"""

    return _get_star_metric_value(snap, key, "bl")


def _get_metric_value(snap: Snapshot, key: str) -> Optional[float]:
    """グラフの1点の値。値が無い・数値でないときは None。"""

    if key.startswith("star_ss_"):
        return _get_ss_star_metric_value(snap, key)
    if key.startswith("star_bl_"):
        return _get_bl_star_metric_value(snap, key)
    if key == "steam_playtime_hours":
        # 保存値は分。グラフは時間で出す
        minutes = getattr(snap, "steam_playtime_minutes", None)
        if type(minutes) is not int or minutes < 0:
            return None
        return minutes / 60.0
    value = getattr(snap, key, None)
    if value is None or isinstance(value, bool):
        return None
    try:
        return float(value)
    except (TypeError, ValueError):
        return None


def _parse_snapshot_datetime(snap: Snapshot) -> datetime:
    """Snapshot の taken_at(ISO8601) を UTC datetime に変換する。"""

    t_str = snap.taken_at
    try:
        if t_str.endswith("Z"):
            t_str = t_str[:-1]
            dt_utc = datetime.fromisoformat(t_str).replace(tzinfo=timezone.utc)
        else:
            dt_utc = datetime.fromisoformat(t_str).replace(tzinfo=timezone.utc)
    except Exception:  # noqa: BLE001
        # 解析に失敗した場合は現在時刻でフォールバック
        dt_utc = datetime.now(timezone.utc)
    return dt_utc


class LineChartWidget(QWidget):
    """単純な折れ線グラフを描画するウィジェット。"""

    def __init__(self, parent: Optional[QWidget] = None) -> None:
        super().__init__(parent)
        self._points: List[Tuple[datetime, float]] = []
        self._label: str = ""
        self._t_min_explicit: Optional[datetime] = None
        self._t_max_explicit: Optional[datetime] = None
        self._y_as_int: bool = False
        self._y_inverted: bool = False
        self._color: QColor = QColor(0, 120, 215)  # 既定は Windows 系アクセントに近い青
        self.setMinimumHeight(180)
        self.setMinimumWidth(260)

    def set_data(
        self,
        points: List[Tuple[datetime, float]],
        label: str,
        t_min: Optional[datetime] = None,
        t_max: Optional[datetime] = None,
        y_as_int: bool = False,
    ) -> None:
        self._points = sorted(points, key=lambda p: p[0])
        self._label = label
        self._t_min_explicit = t_min
        self._t_max_explicit = t_max
        self._y_as_int = y_as_int
        self.update()

    def set_y_inverted(self, inverted: bool) -> None:
        self._y_inverted = inverted
        self.update()

    def set_color(self, color: QColor) -> None:
        """折れ線の色を設定する。"""
        if color.isValid():
            self._color = QColor(color)
            self.update()

    def paintEvent(self, event) -> None:  # type: ignore[override]
        """QWidget.paintEvent のオーバーライド。折れ線グラフを描画する。"""
        painter = QPainter(self)
        painter.setRenderHint(QPainter.RenderHint.Antialiasing, True)
        painter.fillRect(self.rect(), self.palette().window())

        if not self._points:
            painter.setPen(self.palette().text().color())
            font = painter.font()
            font.setPointSize(font.pointSize() + 1)
            painter.setFont(font)
            painter.drawText(self.rect(), Qt.AlignmentFlag.AlignCenter, "No data")
            painter.end()
            return

        margin_left = 60
        margin_right = 20
        margin_top = 20
        margin_bottom = 40

        area = QRect(
            margin_left,
            margin_top,
            max(10, self.width() - margin_left - margin_right),
            max(10, self.height() - margin_top - margin_bottom),
        )

        times = [p[0].timestamp() for p in self._points]
        values = [p[1] for p in self._points]
        # 横軸は指定があれば From/To の範囲を優先し、無ければデータ範囲を使う
        if self._t_min_explicit is not None and self._t_max_explicit is not None:
            t_min = self._t_min_explicit.timestamp()
            t_max = self._t_max_explicit.timestamp()
        else:
            t_min = min(times)
            t_max = max(times)
        v_min = min(values)
        v_max = max(values)

        if t_max == t_min:
            t_max = t_min + 1.0
        if v_max == v_min:
            # すべて同じ値の場合は少しレンジを広げて表示する
            v_max = v_min + 1.0

        def map_x(t: float) -> int:
            return area.left() + int((t - t_min) / (t_max - t_min) * area.width())

        def map_y(v: float) -> int:
            if self._y_inverted:
                return area.top() + int((v - v_min) / (v_max - v_min) * area.height())
            return area.bottom() - int((v - v_min) / (v_max - v_min) * area.height())

        # 軸
        axis_pen = QPen(self.palette().mid().color())
        axis_pen.setWidth(1)
        painter.setPen(axis_pen)
        painter.drawLine(area.bottomLeft(), area.bottomRight())
        painter.drawLine(area.bottomLeft(), area.topLeft())

        # 目盛り (Y軸は4分割程度)
        tick_pen = QPen(self.palette().mid().color())
        text_pen = QPen(self.palette().text().color())
        font = painter.font()
        font.setPointSize(max(6, font.pointSize() - 1))
        painter.setFont(font)

        for i in range(5):
            frac = i / 4.0
            # 反転時は frac の対応する画面 Y 位置を反転させる
            if self._y_inverted:
                frac_screen = 1.0 - frac
            else:
                frac_screen = frac
            y = area.bottom() - int(frac_screen * area.height())
            v = v_min + frac * (v_max - v_min)
            painter.setPen(tick_pen)
            painter.drawLine(area.left() - 4, y, area.left(), y)
            # 目盛りは「届いた値」ではなく軸の位置を示す数字なので、四捨五入する
            # （切り捨てると 0〜3 の目盛りが 0,0,1,2,3 になり、位置とずれる）
            if self._y_as_int:
                text = str(int(round(v)))
            else:
                text = f"{v:.1f}"
            painter.setPen(text_pen)
            painter.drawText(2, y + 4, text)

        # X軸の日付目盛り
        # グラフ幅に応じて 5〜10 本程度になるよう、きりの良い間隔を自動選択する
        x_positions: List[float] = []
        d_start = (self._t_min_explicit.date() if self._t_min_explicit is not None
                   else datetime.fromtimestamp(t_min).astimezone().date())
        d_end = (self._t_max_explicit.date() if self._t_max_explicit is not None
                 else datetime.fromtimestamp(t_max).astimezone().date())
        span_days = max(1, (d_end - d_start).days)

        # 目盛りの最大本数はグラフ幅 ÷ 55px 程度を上限とする
        max_ticks = max(3, area.width() // 55)

        # きりの良い間隔候補（日単位）から max_ticks 以内に収まる最小のものを選ぶ
        interval_days = 365
        for _cand in [1, 2, 3, 5, 7, 10, 14, 21, 30, 60, 90, 180, 365]:
            if span_days / _cand <= max_ticks:
                interval_days = _cand
                break

        cur = d_start
        while cur <= d_end:
            dt_tick = datetime(cur.year, cur.month, cur.day, 0, 0, 0)
            x_positions.append(dt_tick.timestamp())
            cur += timedelta(days=interval_days)
        # 末尾が d_end と離れている場合は終端を追加
        dt_end_ts = datetime(d_end.year, d_end.month, d_end.day, 0, 0, 0).timestamp()
        if not x_positions or abs(x_positions[-1] - dt_end_ts) > interval_days * 86400 * 0.5:
            x_positions.append(dt_end_ts)

        for t in x_positions:
            x = map_x(t)
            dt = datetime.fromtimestamp(t).astimezone()
            text = dt.strftime("%m-%d")
            painter.setPen(tick_pen)
            painter.drawLine(x, area.bottom(), x, area.bottom() + 4)
            painter.setPen(text_pen)
            painter.drawText(x - 20, area.bottom() + 16, 40, 16, Qt.AlignmentFlag.AlignHCenter, text)

        # 折れ線（データそのままを直線で結ぶ）
        line_pen = QPen(self._color)
        line_pen.setWidth(2)
        painter.setPen(line_pen)

        last_x: Optional[int] = None
        last_y: Optional[int] = None
        for dt_val, v in self._points:
            x = map_x(dt_val.timestamp())
            y = map_y(v)
            if last_x is not None and last_y is not None:
                painter.drawLine(last_x, last_y, x, y)
            last_x, last_y = x, y

        # 1 点だけの場合は小さな点を描いておく
        if len(self._points) == 1:
            x = map_x(self._points[0][0].timestamp())
            y = map_y(self._points[0][1])
            painter.drawEllipse(x - 2, y - 2, 4, 4)

        # タイトル
        if self._label:
            title_font = QFont(painter.font())
            title_font.setBold(True)
            painter.setFont(title_font)
            painter.setPen(self.palette().text().color())
            painter.drawText(
                margin_left,
                4,
                max(10, self.width() - margin_left - margin_right),
                margin_top + 12,
                Qt.AlignmentFlag.AlignLeft | Qt.AlignmentFlag.AlignBottom,
                self._label,
            )

        painter.end()


class _GraphListWidget(QListWidget):
    """グラフ用のリスト。IconMode + setItemWidget の並べ替えを自前で処理する。

    QListWidget の InternalMove は setItemWidget で載せたウィジェットを
    移動時に引き継がないため、ドロップが失敗したり空セルになったりする
    （位置やタイミングで「できたりできなかったり」する）。そこで dropEvent を
    オーバーライドし、Qt 本体の移動は行わずに親へ並べ替えを依頼する。
    """

    def __init__(self, owner: "SnapshotGraphDialog") -> None:
        super().__init__(owner)
        self._owner = owner

    def startDrag(self, supportedActions) -> None:  # type: ignore[override]
        # MoveAction のままだと Qt が元アイテムを自動削除し、自前の並べ替えと
        # 二重処理になってしまう。CopyAction で実行して自動削除を抑止する。
        super().startDrag(Qt.DropAction.CopyAction)

    def dragEnterEvent(self, event) -> None:  # type: ignore[override]
        if event.source() is self:
            event.accept()
        else:
            super().dragEnterEvent(event)

    def dragMoveEvent(self, event) -> None:  # type: ignore[override]
        if event.source() is self:
            event.accept()
        else:
            super().dragMoveEvent(event)

    def dropEvent(self, event) -> None:  # type: ignore[override]
        if event.source() is not self:
            super().dropEvent(event)
            return
        src_row = self.currentRow()
        pos = event.position().toPoint()
        target_item = self.itemAt(pos)
        dst_row = self.count() - 1 if target_item is None else self.row(target_item)
        # Qt 本体の InternalMove は呼ばず（ウィジェットが失われるため）自前で並べ替える
        self._owner._move_graph(src_row, dst_row)
        event.accept()


class SnapshotGraphDialog(QDialog):
    """スナップショットを期間で絞りつつ、複数の項目グラフを並べて表示するダイアログ。"""

    def __init__(self, parent: Optional[QWidget], snapshots: List[Snapshot]) -> None:
        super().__init__(parent)
        set_window_title(self, *GRAPH_TITLE)
        # 全体は大きめに取り、グラフ自体はコンパクトにする
        self.resize(1240, 700)

        self._snapshots = list(snapshots)
        self._snapshots.sort(key=lambda s: s.taken_at)

        layout = QVBoxLayout(self)

        # 上部: 期間(from/to) と グラフ追加ボタン
        control_row = QHBoxLayout()

        control_row.addWidget(make_label("From:", "開始:"))
        self.from_date = QDateEdit(self)
        self.from_date.setCalendarPopup(True)
        self.from_date.setMinimumWidth(110)
        control_row.addWidget(self.from_date)

        control_row.addWidget(make_label("To:", "終了:"))
        self.to_date = QDateEdit(self)
        self.to_date.setCalendarPopup(True)
        self.to_date.setMinimumWidth(110)
        control_row.addWidget(self.to_date)

        # To の右に「Latest」ボタンを配置し、押下で To を今日に設定する
        self.to_latest_btn = QPushButton(self)
        set_text(self.to_latest_btn, *term("latest"))
        set_tooltip(self.to_latest_btn, "Set To date to today", "終了日を今日の日付に設定します")
        self.to_latest_btn.clicked.connect(self._on_to_latest_clicked)
        control_row.addWidget(self.to_latest_btn)

        # 右端側に Default Layout / Add Graph ボタンを寄せる
        control_row.addStretch(1)
        default_layout_btn = QPushButton(self)
        set_text(default_layout_btn, "Default Layout", "デフォルトレイアウト")
        set_tooltip(
            default_layout_btn,
            "Resize the window to fit the 3×3 graph grid",
            "3×3 のグラフが収まるように、ウィンドウのサイズを調整します",
        )
        default_layout_btn.clicked.connect(self._on_default_layout)
        control_row.addWidget(default_layout_btn)
        add_btn = QPushButton()
        set_text(add_btn, "Add Graph", "グラフを追加")
        add_btn.clicked.connect(self._add_graph)
        control_row.addWidget(add_btn)

        layout.addLayout(control_row)

        # 中央: 複数グラフを並べるリスト（ドラッグ＆ドロップで並べ替え可）
        # 横方向に左上から右へ配置し、幅に応じて折り返す。
        self.list_widget = _GraphListWidget(self)
        self.list_widget.setViewMode(QListView.ViewMode.IconMode)
        self.list_widget.setFlow(QListView.Flow.LeftToRight)
        self.list_widget.setWrapping(True)
        self.list_widget.setResizeMode(QListView.ResizeMode.Adjust)
        self.list_widget.setSpacing(8)
        self.list_widget.setMovement(QListView.Movement.Snap)
        self.list_widget.setDragDropMode(QAbstractItemView.DragDropMode.InternalMove)
        # ドラッグ開始には選択が必要なので、単一選択にしておく
        self.list_widget.setSelectionMode(QAbstractItemView.SelectionMode.SingleSelection)
        layout.addWidget(self.list_widget, 1)

        # 下部: 閉じるボタン
        button_row = QHBoxLayout()
        button_row.addStretch(1)
        close_btn = QPushButton()
        set_text(close_btn, "Close", "閉じる")
        close_btn.clicked.connect(self.accept)
        button_row.addWidget(close_btn)
        layout.addLayout(button_row)

        self._metric_defs: List[_MetricDef] = self._build_metric_defs()

        self._init_dates()

        self.from_date.dateChanged.connect(self._on_controls_changed)
        self.to_date.dateChanged.connect(self._on_controls_changed)

        # 保存済みレイアウトがあれば復元し、無ければデフォルトで 1 つグラフを追加
        loaded = self._load_saved_state()
        if not loaded:
            self._add_graph()
            # 初回オープン時はウィンドウの縦横をデフォルトレイアウト(3×3)に合わせる
            self.resize(self._default_layout_size())
        self._update_all_charts()

    def _on_to_latest_clicked(self) -> None:
        """To 日付を今日に設定する。"""

        self.to_date.setDate(QDate.currentDate())

    # --- 設定保存/復元 ---

    @staticmethod
    def _settings_path() -> Path:
        return BASE_DIR / "cache" / "snapshot_graph.json"

    def _init_dates(self) -> None:
        if not self._snapshots:
            today = QDate.currentDate()
            self.from_date.setDate(today)
            self.to_date.setDate(today)
            return

        # 日付はローカル時刻で数える（目盛りもローカル時刻の %m-%d で描いている）
        dt_list = [_parse_snapshot_datetime(s).astimezone() for s in self._snapshots]
        d_min = min(dt_list).date()
        d_max = max(dt_list).date()

        self.from_date.setDate(QDate(d_min.year, d_min.month, d_min.day))
        self.to_date.setDate(QDate(d_max.year, d_max.month, d_max.day))

    def _load_saved_state(self) -> bool:
        """保存済みの From/To とグラフ配置を復元する。

        プレイヤーごとではなく 1 つだけ全体設定として保持する。
        """

        path = self._settings_path()
        if not path.exists():
            return False

        try:
            import json

            data = json.loads(path.read_text(encoding="utf-8"))
        except Exception:  # noqa: BLE001
            return False

        # From/To 日付
        from_str = data.get("from")
        to_str = data.get("to")
        try:
            if isinstance(from_str, str):
                d_from = date.fromisoformat(from_str)
                self.from_date.setDate(QDate(d_from.year, d_from.month, d_from.day))
            if isinstance(to_str, str):
                d_to = date.fromisoformat(to_str)
                self.to_date.setDate(QDate(d_to.year, d_to.month, d_to.day))
        except Exception:  # noqa: BLE001
            # 日付復元に失敗しても無視し、スナップショットからの初期値を使う
            pass

        # ウィンドウサイズ
        _w = data.get("window_width")
        _h = data.get("window_height")
        if isinstance(_w, int) and isinstance(_h, int) and _w > 0 and _h > 0:
            self.resize(_w, _h)

        # グラフ配置
        graphs_cfg = data.get("graphs")
        if not isinstance(graphs_cfg, list):
            return False

        # 一旦グラフを空にしてから再構築する
        # （通常は起動時で空だが、安全のためクリアする）
        while self.list_widget.count() > 0:
            item = self.list_widget.takeItem(0)
            w = self.list_widget.itemWidget(item)
            if isinstance(w, _GraphItemWidget):
                w.deleteLater()

        added = False
        metric_keys = {m.key for m in self._metric_defs}
        for g in graphs_cfg:
            if not isinstance(g, dict):
                continue
            key = g.get("metric_key")
            if not isinstance(key, str) or key not in metric_keys:
                continue
            inverted = bool(g.get("inverted", False))
            color = g.get("color") if isinstance(g.get("color"), str) else None
            self._add_graph_internal(metric_key=key, inverted=inverted, color=color)
            added = True

        return added

    def _build_metric_defs(self) -> List[_MetricDef]:
        """グラフ表示の対象とする Snapshot の数値項目定義。"""

        # *_total_maps と milestones_total はランク譜面・マイルストーンの総数で、プレイヤーの記録ではないので入れない。
        metrics: List[_MetricDef] = [
            _MetricDef("scoresaber_pp", "ScoreSaber PP", is_int=False),
            _MetricDef("scoresaber_rank_global", "ScoreSaber Global Rank", is_int=True),
            _MetricDef("scoresaber_rank_country", "ScoreSaber Country Rank", is_int=True),
            _MetricDef("scoresaber_average_ranked_acc", "ScoreSaber Avg Ranked ACC", is_int=False),
            _MetricDef("scoresaber_total_play_count", "ScoreSaber Total Play Count", is_int=True),
            _MetricDef("scoresaber_ranked_play_count", "ScoreSaber Ranked Play Count", is_int=True),
            _MetricDef("beatleader_pp", "BeatLeader PP", is_int=False),
            _MetricDef("beatleader_pass_pp", "BeatLeader Pass PP", is_int=False),
            _MetricDef("beatleader_acc_pp", "BeatLeader Acc PP", is_int=False),
            _MetricDef("beatleader_tech_pp", "BeatLeader Tech PP", is_int=False),
            _MetricDef("beatleader_prestige", "BeatLeader Prestige", is_int=True),
            _MetricDef("beatleader_level", "BeatLeader Level", is_int=True),
            _MetricDef("beatleader_experience", "BeatLeader Experience", is_int=True),
            _MetricDef("beatleader_rank_global", "BeatLeader Global Rank", is_int=True),
            _MetricDef("beatleader_rank_country", "BeatLeader Country Rank", is_int=True),
            _MetricDef("beatleader_average_ranked_acc", "BeatLeader Avg Ranked ACC", is_int=False),
            _MetricDef("beatleader_total_play_count", "BeatLeader Total Play Count", is_int=True),
            _MetricDef("beatleader_ranked_play_count", "BeatLeader Ranked Play Count", is_int=True),
            _MetricDef("accsaber_reloaded_overall_ap", "AccSaber Overall AP", is_int=False),
            _MetricDef("accsaber_reloaded_true_ap", "AccSaber True AP", is_int=False),
            _MetricDef("accsaber_reloaded_standard_ap", "AccSaber Standard AP", is_int=False),
            _MetricDef("accsaber_reloaded_tech_ap", "AccSaber Tech AP", is_int=False),
            _MetricDef("accsaber_reloaded_overall_rank", "AccSaber Overall Global Rank", is_int=True),
            _MetricDef("accsaber_reloaded_overall_rank_country", "AccSaber Overall Country Rank", is_int=True),
            _MetricDef("accsaber_reloaded_true_rank", "AccSaber True Global Rank", is_int=True),
            _MetricDef("accsaber_reloaded_true_rank_country", "AccSaber True Country Rank", is_int=True),
            _MetricDef("accsaber_reloaded_standard_rank", "AccSaber Standard Global Rank", is_int=True),
            _MetricDef("accsaber_reloaded_standard_rank_country", "AccSaber Standard Country Rank", is_int=True),
            _MetricDef("accsaber_reloaded_tech_rank", "AccSaber Tech Global Rank", is_int=True),
            _MetricDef("accsaber_reloaded_tech_rank_country", "AccSaber Tech Country Rank", is_int=True),
            _MetricDef("accsaber_reloaded_overall_ranked_plays", "AccSaber Overall Play Count", is_int=True),
            _MetricDef("accsaber_reloaded_true_ranked_plays", "AccSaber True Play Count", is_int=True),
            _MetricDef("accsaber_reloaded_standard_ranked_plays", "AccSaber Standard Play Count", is_int=True),
            _MetricDef("accsaber_reloaded_tech_ranked_plays", "AccSaber Tech Play Count", is_int=True),
            _MetricDef("accsaber_reloaded_overall_avg_acc", "AccSaber Overall Avg ACC", is_int=False),
            _MetricDef("accsaber_reloaded_true_avg_acc", "AccSaber True Avg ACC", is_int=False),
            _MetricDef("accsaber_reloaded_standard_avg_acc", "AccSaber Standard Avg ACC", is_int=False),
            _MetricDef("accsaber_reloaded_tech_avg_acc", "AccSaber Tech Avg ACC", is_int=False),
            _MetricDef("accsaber_reloaded_xp", "AccSaber XP", is_int=False),
            _MetricDef("accsaber_reloaded_xp_level", "AccSaber LV", is_int=True),
            _MetricDef("accsaber_reloaded_xp_rank", "AccSaber XP Rank", is_int=True),
            _MetricDef("accsaber_reloaded_xp_rank_country", "AccSaber XP Country Rank", is_int=True),
            _MetricDef("accsaber_reloaded_milestones_completed", "AccSaber Milestones", is_int=True),
            _MetricDef("accsaber_reloaded_overall_skill_level", "AccSaber Overall Skill Level", is_int=False),
            _MetricDef("accsaber_reloaded_true_skill_level", "AccSaber True Skill Level", is_int=False),
            _MetricDef("accsaber_reloaded_standard_skill_level", "AccSaber Standard Skill Level", is_int=False),
            _MetricDef("accsaber_reloaded_tech_skill_level", "AccSaber Tech Skill Level", is_int=False),
            # Steam の累計プレイ時間（保存値は分、グラフは時間）
            _MetricDef("steam_playtime_hours", "Steam Playtime (h)", is_int=False),
        ]

        # Stats(ScoreSaber 側) の★別統計（_STAR_METRIC_KINDS の項目）
        star_values_ss: List[int] = []
        seen_stars_ss = set()
        for snap in self._snapshots:
            for s in snap.star_stats:
                if s.star not in seen_stars_ss:
                    seen_stars_ss.add(s.star)
                    star_values_ss.append(s.star)

        star_values_ss.sort()
        for star in star_values_ss:
            for kind, kind_label, is_int in _STAR_METRIC_KINDS:
                metrics.append(_MetricDef(f"star_ss_{star}_{kind}", f"SS★{star} {kind_label}", is_int=is_int))

        # Stats(BeatLeader 側) の★別統計（_STAR_METRIC_KINDS ＋ 左右の Avg ACC）
        star_values_bl: List[int] = []
        seen_stars_bl = set()
        for snap in self._snapshots:
            for s in snap.beatleader_star_stats:
                if s.star not in seen_stars_bl:
                    seen_stars_bl.add(s.star)
                    star_values_bl.append(s.star)

        star_values_bl.sort()
        for star in star_values_bl:
            for kind, kind_label, is_int in _STAR_METRIC_KINDS + _STAR_METRIC_KINDS_BL_ONLY:
                metrics.append(_MetricDef(f"star_bl_{star}_{kind}", f"BL★{star} {kind_label}", is_int=is_int))

        return metrics

    def _on_controls_changed(self, *args) -> None:  # noqa: ANN002, ARG002
        # from > to になってしまった場合は、簡易的に調整する
        if self.from_date.date() > self.to_date.date():
            self.to_date.setDate(self.from_date.date())
        self._update_all_charts()

    def _date_range_py(self) -> Tuple[date, date]:
        d_from_q = self.from_date.date()
        d_to_q = self.to_date.date()
        d_from_py = date(d_from_q.year(), d_from_q.month(), d_from_q.day())
        d_to_py = date(d_to_q.year(), d_to_q.month(), d_to_q.day())
        return d_from_py, d_to_py

    def _graph_widgets(self) -> List["_GraphItemWidget"]:
        widgets: List["_GraphItemWidget"] = []
        for i in range(self.list_widget.count()):
            item = self.list_widget.item(i)
            w = self.list_widget.itemWidget(item)
            if isinstance(w, _GraphItemWidget):
                widgets.append(w)
        return widgets

    def _update_all_charts(self) -> None:
        d_from_py, d_to_py = self._date_range_py()
        for w in self._graph_widgets():
            w.set_date_range(d_from_py, d_to_py)

    def _add_graph(self) -> None:
        self._add_graph_internal(metric_key=None)

    def _add_graph_internal(
        self,
        metric_key: Optional[str] = None,
        inverted: bool = False,
        color: Optional[str] = None,
    ) -> None:
        item = QListWidgetItem(self.list_widget)
        widget = _GraphItemWidget(
            self,
            self._snapshots,
            self._metric_defs,
            initial_metric_key=metric_key,
            initial_inverted=inverted,
            initial_color=color,
        )
        item.setSizeHint(widget.sizeHint())
        self.list_widget.addItem(item)
        self.list_widget.setItemWidget(item, widget)

        # 現在の期間で初期表示
        d_from_py, d_to_py = self._date_range_py()
        widget.set_date_range(d_from_py, d_to_py)

    def _graph_configs(self) -> List[dict]:
        """現在のグラフ配置を設定 dict のリストとして取得する（未選択も保持）。"""
        configs: List[dict] = []
        for w in self._graph_widgets():
            configs.append({
                "metric_key": w._current_metric_key(),
                "inverted": w._invert_btn.isChecked(),
                "color": w._color.name(),
            })
        return configs

    def _rebuild_graphs(self, configs: List[dict]) -> None:
        """既存グラフを全て破棄し、configs の順序で作り直す。"""
        while self.list_widget.count() > 0:
            item = self.list_widget.takeItem(0)
            w = self.list_widget.itemWidget(item)
            if isinstance(w, _GraphItemWidget):
                w.deleteLater()
        for c in configs:
            self._add_graph_internal(
                metric_key=c.get("metric_key"),
                inverted=bool(c.get("inverted")),
                color=c.get("color"),
            )
        self._update_all_charts()

    def _move_graph(self, src_row: int, dst_row: int) -> None:
        """src_row のグラフを dst_row の位置へ移動する。"""
        configs = self._graph_configs()
        n = len(configs)
        if src_row < 0 or src_row >= n or src_row == dst_row:
            return
        moved = configs.pop(src_row)
        if dst_row < 0 or dst_row > len(configs):
            dst_row = len(configs)
        configs.insert(dst_row, moved)
        self._rebuild_graphs(configs)

    def _default_layout_size(self) -> QSize:
        """3×3 のグラフが収まるウィンドウサイズを返す。"""
        # グラフ 1 個分のサイズ（既存アイテムがあればそのサイズヒント、無ければ最小値）
        if self.list_widget.count() > 0:
            cell = self.list_widget.item(0).sizeHint()
        else:
            cell = QSize(280, 220)
        spacing = self.list_widget.spacing()
        cols = rows = 3
        vbar = self.list_widget.verticalScrollBar().sizeHint().width()
        frame = self.list_widget.frameWidth() * 2

        list_w = cols * cell.width() + (cols + 1) * spacing + frame + vbar
        list_h = rows * cell.height() + (rows + 1) * spacing + frame

        # 上部コントロール行・下部ボタン行・レイアウト余白ぶんを加算する
        extra_w = 24
        extra_h = 100
        return QSize(list_w + extra_w, list_h + extra_h)

    def _on_default_layout(self) -> None:
        """3×3 のグラフが収まるようにウィンドウサイズを調整する。"""
        self.resize(self._default_layout_size())
        self._save_state()

    def _remove_graph_widget(self, widget: "_GraphItemWidget") -> None:
        for i in range(self.list_widget.count()):
            item = self.list_widget.item(i)
            if self.list_widget.itemWidget(item) is widget:
                self.list_widget.takeItem(i)
                widget.deleteLater()
                break

    def _save_state(self) -> None:
        """現在の From/To とグラフ配置を設定ファイルに保存する。"""

        try:
            import json

            d_from, d_to = self._date_range_py()
            graphs_cfg: list[dict[str, object]] = []
            for w in self._graph_widgets():
                key = w._current_metric_key()
                if not key:
                    continue
                graphs_cfg.append({
                    "metric_key": key,
                    "inverted": w._invert_btn.isChecked(),
                    "color": w._color.name(),
                })

            payload = {
                "from": d_from.isoformat(),
                "to": d_to.isoformat(),
                "graphs": graphs_cfg,
                "window_width": self.width(),
                "window_height": self.height(),
            }
            path = self._settings_path()
            path.parent.mkdir(parents=True, exist_ok=True)
            atomic_write_text(path, json.dumps(payload, ensure_ascii=False, indent=2), encoding="utf-8")
        except Exception:  # noqa: BLE001
            # 保存失敗は致命的ではないので黙って無視
            return

    def done(self, result: int) -> None:  # type: ignore[override]
        # ダイアログを閉じるタイミングでレイアウトを保存しておく
        self._save_state()
        super().done(result)


class _GraphItemWidget(QWidget):
    """1つのメトリクス用の小さなグラフ＋コントロール。"""

    def __init__(
        self,
        dialog: SnapshotGraphDialog,
        snapshots: List[Snapshot],
        metric_defs: List[_MetricDef],
        initial_metric_key: Optional[str] = None,
        initial_inverted: bool = False,
        initial_color: Optional[str] = None,
    ) -> None:
        super().__init__(dialog)
        self._dialog = dialog
        self._snapshots = list(snapshots)
        self._metric_defs = list(metric_defs)
        self._d_from: Optional[date] = None
        self._d_to: Optional[date] = None

        # 折れ線の色（保存値があれば復元、無ければ既定の青）
        self._color: QColor = QColor(0, 120, 215)
        if initial_color:
            c = QColor(initial_color)
            if c.isValid():
                self._color = c

        layout = QVBoxLayout(self)
        layout.setContentsMargins(4, 4, 4, 4)

        # 上: Metric 選択と反転ボタン、削除ボタン
        top_row = QHBoxLayout()
        top_row.addWidget(make_label("Metric:", "指標:"))
        self.metric_combo = QComboBox(self)
        # ★別の項目が★ごとに10〜12個あり一覧が長いので、一度に見える行を増やす
        self.metric_combo.setMaxVisibleItems(24)
        for m in self._metric_defs:
            self.metric_combo.addItem(m.label, userData=m.key)
        top_row.addWidget(self.metric_combo, 1)

        self._invert_btn = QPushButton("↕", self)
        set_tooltip(self._invert_btn, "Flip Y axis", "Y 軸を反転します")
        self._invert_btn.setCheckable(True)
        self._invert_btn.setFixedWidth(30)
        self._invert_btn.toggled.connect(self._on_invert_toggled)
        top_row.addWidget(self._invert_btn)

        # 色選択ボタン（ボタン自体を現在の色で塗り、押下でカラーダイアログを開く）
        self._color_btn = QPushButton(self)
        set_tooltip(self._color_btn, "Change line color", "線の色を変更します")
        self._color_btn.setFixedWidth(30)
        self._color_btn.clicked.connect(self._on_color_clicked)
        top_row.addWidget(self._color_btn)

        remove_btn = QPushButton()
        set_text(remove_btn, "Remove", "削除")
        remove_btn.clicked.connect(self._on_remove_clicked)
        top_row.addWidget(remove_btn)

        layout.addLayout(top_row)

        # 下: グラフ
        self.chart = LineChartWidget(self)
        layout.addWidget(self.chart)

        # 初期色をチャートとボタンに反映する
        self.chart.set_color(self._color)
        self._update_color_button()

        self.metric_combo.currentIndexChanged.connect(self._on_metric_changed)

        # 保存済みのメトリクキーがあればそれを選択する
        if initial_metric_key is not None:
            for idx in range(self.metric_combo.count()):
                data = self.metric_combo.itemData(idx)
                if isinstance(data, str) and data == initial_metric_key:
                    self.metric_combo.setCurrentIndex(idx)
                    break

        # 反転状態を復元する（シグナルを切らずにセットすると _on_invert_toggled が呼ばれるが
        # この時点では chart が存在するので問題ない）
        if initial_inverted:
            self._invert_btn.setChecked(True)

    def sizeHint(self) -> QSize:  # type: ignore[override]
        # 固定に近い幅・高さを返して、リスト側で横並び・折り返ししやすくする
        base = super().sizeHint()
        w = max(base.width(), 280)
        h = max(base.height(), 220)
        return QSize(w, h)

    def _current_metric_key(self) -> Optional[str]:
        idx = self.metric_combo.currentIndex()
        if idx < 0:
            return None
        data = self.metric_combo.itemData(idx)
        if isinstance(data, str):
            return data
        return None

    def set_date_range(self, d_from: date, d_to: date) -> None:
        self._d_from = d_from
        self._d_to = d_to
        self._update_chart()

    def _on_metric_changed(self, *args) -> None:  # noqa: ANN002, ARG002
        self._update_chart()

    def _on_remove_clicked(self) -> None:
        self._dialog._remove_graph_widget(self)

    def _on_invert_toggled(self, checked: bool) -> None:
        self.chart.set_y_inverted(checked)

    def _on_color_clicked(self) -> None:
        """カラーダイアログを開いて折れ線の色を変更する。"""
        color = QColorDialog.getColor(self._color, self, "Select line color")
        if color.isValid():
            self._color = color
            self.chart.set_color(color)
            self._update_color_button()

    def _update_color_button(self) -> None:
        """色選択ボタンの見た目を現在の色で塗る。"""
        self._color_btn.setStyleSheet(
            f"background-color: {self._color.name()}; border: 1px solid #888;"
        )

    def _update_chart(self) -> None:
        key = self._current_metric_key()
        if not key or self._d_from is None or self._d_to is None:
            self.chart.set_data([], "")
            return

        d_from_py = self._d_from
        d_to_py = self._d_to

        # 日単位で 1 点に集約する（同じ日のスナップショットが複数ある場合は「その日の最後の値」を採用）
        day_values: dict[date, float] = {}
        for snap in self._snapshots:
            # UTC の日付で数えると、日本時間 0〜9 時のスナップショットが前の日の点になる。ローカル時刻の日付で数える。
            d = _parse_snapshot_datetime(snap).astimezone().date()
            if not (d_from_py <= d <= d_to_py):
                continue

            v = _get_metric_value(snap, key)
            if v is None:
                continue

            # 同じ日付が複数ある場合は、後に来た（より新しい）値で上書きする
            day_values[d] = v

        points: List[Tuple[datetime, float]] = []
        for d, v in sorted(day_values.items(), key=lambda item: item[0]):
            dt_plot = datetime(d.year, d.month, d.day, 0, 0, 0)
            points.append((dt_plot, v))

        metric_def = next((m for m in self._metric_defs if m.key == key), None)
        label = metric_def.label if metric_def is not None else key
        y_as_int = bool(metric_def is not None and metric_def.is_int)

        if not points:
            self.chart.set_data([], label, y_as_int=y_as_int)
            return

        # X 軸は From 日の 00:00 〜 「最後のデータ日」の 00:00 をカバーする
        # （最後のデータ日が一番右端に来るようにする）
        last_date = points[-1][0].date()
        t_min = datetime(d_from_py.year, d_from_py.month, d_from_py.day, 0, 0, 0)
        t_max = datetime(last_date.year, last_date.month, last_date.day, 0, 0, 0)

        self.chart.set_data(points, label, t_min=t_min, t_max=t_max, y_as_int=y_as_int)
