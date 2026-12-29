"""Playlist 画面 — ScoreSaber / BeatLeader / AccSaber の
ランクマップ、または任意の .bplist ファイルを一覧表示してフィルタ・ソート・一括出力を行う画面。

AccSaber は API から取得するためネットワーク接続が必要。
"""
from __future__ import annotations

import base64
import copy
import hashlib
import html
import json
import math
import os
import re
import shutil
import tempfile
import threading
from urllib.parse import quote
import zipfile
from collections import OrderedDict
from contextlib import contextmanager
from dataclasses import dataclass, field, replace
from datetime import datetime, timedelta, timezone
from functools import cmp_to_key
from pathlib import Path
from typing import Callable, Dict, List, Optional, Tuple

import requests

from shiboken6 import isValid
from PySide6.QtCore import (
    Qt, QObject, Signal, QUrl, QSize, QDate, QTimer, QEvent, QCollator,
    QPersistentModelIndex, QPointF, QRect, QRectF,
)
from PySide6.QtGui import QColor, QImage, QPainter, QFont, QPixmap, QDesktopServices, QIcon, QPalette, QPen, QPolygonF
from PySide6.QtNetwork import QNetworkAccessManager, QNetworkProxy, QNetworkReply, QNetworkRequest
from PySide6.QtSvg import QSvgRenderer
from PySide6.QtWidgets import (
    QAbstractButton,
    QToolTip,
    QAbstractItemView,
    QAbstractSpinBox,
    QComboBox,
    QDialog,
    QDialogButtonBox,
    QDoubleSpinBox,
    QDateEdit,
    QFileDialog,
    QGridLayout,
    QGroupBox,
    QBoxLayout,
    QHBoxLayout,
    QHeaderView,
    QLabel,
    QLineEdit,
    QListWidget,
    QListWidgetItem,
    QMainWindow,
    QMessageBox,
    QPushButton,
    QRadioButton,
    QButtonGroup,
    QScrollArea,
    QSizePolicy,
    QSpinBox,
    QSplitter,
    QTabWidget,
    QTableWidget,
    QTableWidgetItem,
    QVBoxLayout,
    QWidget,
    QProgressDialog,
    QProgressBar,
    QApplication,
    QCheckBox,
    QMenu,
    QProxyStyle,
    QSlider,
    QStackedWidget,
    QStyle,
    QStyleOptionHeader,
    QStyleOptionViewItem,
    QPlainTextEdit,
    QTextBrowser,
    QTextEdit,
    QAbstractItemDelegate,
    QStyledItemDelegate,
)

from .tooltips import (
    PLAYLIST_WINDOW_TITLE, add_language_listener, localize_button_box, make_label, set_placeholder, set_text,
    set_tooltip, set_window_title, term, ui_text,
)
from .numfmt import MISSING, fmt, or_missing
from .modifiers import accsaber_mods, classify_play, parse_modifiers
from .snapshot import BASE_DIR, RESOURCES_DIR
from .accsaber_reloaded import is_pending_difficulty as _is_rl_pending_difficulty
from . import ss_realm, tinyhonyakurouter_client, mtran, ollama
from .playlist import map_memo
from .playlist.memo_markup import display_html
from .playlist.memo_editor import MemoEditor
from .playlist.memo_presets import in_memo, ranked_lines, reweight_lines
from .playlist.reweight_panel import ReweightPanel
from .playlist import gc_pause, installed_maps, score_files
from .playlist.batch_config import (
    BatchConfig as _BatchConfig,
    load_enabled_playlist_batch_configs as _load_enabled_playlist_batch_configs,
    load_playlist_batch_configs as _load_playlist_batch_configs,
    save_playlist_batch_configs as _save_playlist_batch_configs,
)
from .playlist.window_state import (
    has_saved_playlist_window_state,
    load_playlist_window_payload,
    save_playlist_window_payload,
)
from .beatleader_mapper_cache import build_bl_mapper_played_cache_from_local, load_bl_mapper_played_cache, refresh_bl_mapper_played_cache
from .beatsaver_cache import (
    BEATSAVER_API_BASE, _has_full_beatsaver_meta, _lookup_done, _matching_meta, _metric,
    load_beatsaver_meta_cache, update_beatsaver_meta_cache, upsert_beatsaver_meta_cache,
)
from .settings_store import (
    load_beatsaber_dir as _load_beatsaber_dir_setting,
    load_mapper_load_new_after_maps as _load_mapper_load_new_after_maps_setting,
    load_playlist_export_dir as _load_playlist_export_dir_setting,
    save_beatsaber_dir as _save_beatsaber_dir_setting,
    save_playlist_export_dir as _save_playlist_export_dir_setting,
)
from . import ss_reweight_history
from .ss_reweight_history import (
    SHORT_NAMES, chart_history, load_charts, load_stars, lookup_chart, lookup_history, reweight_history, star_trend,
    PPV3_PERIOD, load_periods, star_delta,
)
from .theme import detect_system_dark, is_crystal, is_dark, table_stylesheet
from .http_client import make_session, get_shared_session as _get_shared_session


def _OPEN_PLAYLIST_TITLE() -> str:
    return ui_text("Open Playlist", "プレイリストを開く")


def _LOAD_ERROR_TITLE() -> str:
    return ui_text("Load Error", "読み込みエラー")


def _DELETE_MAP_TITLE() -> str:
    return ui_text("Delete Map", "マップの削除")


def _DOWNLOAD_TITLE() -> str:
    return ui_text("Download", "ダウンロード")


def _ADD_TO_BATCH_TITLE() -> str:
    return ui_text("Add to Batch", "Batch に追加")


def _NO_PRESETS_TEXT() -> str:
    return ui_text("No presets checked.", "プリセットにチェックが入っていません。")


def _localize_covers_title(title: str) -> tuple[str, str]:
    """カバー一覧の見出し（"Export Complete — 3 file(s)" など）の日本語を作る。"""
    japanese = title
    match = re.fullmatch(r"Export Complete(?: — (\d+) file\(s\))?", title)
    if match:
        japanese = "出力完了" + (f" — {match.group(1)} 件" if match.group(1) else "")
    elif title.startswith("Cover Preview — "):
        japanese = "カバーのプレビュー — " + title[len("Cover Preview — "):]
    return title, japanese


_MTRAN_TIMEOUT_MS = 30_000
_MTRAN_DELAY_MS = 250  # 行を続けて移動している間は要求を送らない


class _SwapSortArrowStyle(QProxyStyle):
    """ソート矢印を昇順=↑、降順=↓ の直感的表示にするプロキシスタイル。

    Qt デフォルトは昇順=↓、降順=↑ となっているため逆転する。
    """

    @staticmethod
    def _arrow_rect(option, widget) -> QRect:
        """Memo 列と Miss の列の矢印が見出しの文字に重なる幅なら、右端の余白へ寄せた位置を返す。"""
        rect = QRect(option.rect)
        col = option.section if isinstance(widget, QHeaderView) else -1
        if col == _COL_MEMO or _STATS_START <= col < _STATS_END:
            # 矢印は列の右端から 20px の位置に幅 12 で描かれる。見出しのドラッグ中の像は原点が違うので相対で動かす
            text_width = widget.fontMetrics().horizontalAdvance(_COL_LABELS[col] if col == _COL_MEMO else _MISS_HEADER)
            if col != _COL_MEMO:
                text_width += 20  # サービスのアイコンと余白
            if widget.sectionSize(col) - 20 < text_width:
                rect.translate(7, 0)
        return rect

    def drawPrimitive(self, element, option, painter, widget=None) -> None:
        """Qt 既定と逆向きのソート矢印になるようヘッダ描画を差し替える。"""
        if (
            element == QStyle.PrimitiveElement.PE_IndicatorHeaderArrow
            and isinstance(option, QStyleOptionHeader)
        ):
            opt = QStyleOptionHeader(option)
            si = opt.sortIndicator  # type: ignore[attr-defined]
            SortDown = QStyleOptionHeader.SortIndicator.SortDown  # type: ignore[attr-defined]
            SortUp = QStyleOptionHeader.SortIndicator.SortUp  # type: ignore[attr-defined]
            if si == SortDown:
                opt.sortIndicator = SortUp  # type: ignore[attr-defined]
            elif si == SortUp:
                opt.sortIndicator = SortDown  # type: ignore[attr-defined]
            opt.rect = self._arrow_rect(option, widget)  # type: ignore[attr-defined]
            super().drawPrimitive(element, opt, painter, widget)
        else:
            super().drawPrimitive(element, option, painter, widget)


def _release_navigation_blocking_focus() -> None:
    """↑↓ を自前で消費するウィジェット（リスト/コンボ/スピン）のフォーカスを外す。"""
    focus = QApplication.focusWidget()
    if isinstance(focus, (QAbstractItemView, QComboBox, QAbstractSpinBox)):
        focus.clearFocus()


class _PlaylistTableWidget(QTableWidget):
    @staticmethod
    def _blend_colors(base: QColor, overlay: QColor, alpha_override: Optional[float] = None) -> QColor:
        """ベース色へ選択色を重ねた合成色を返す。"""
        alpha = overlay.alphaF() if alpha_override is None else max(0.0, min(1.0, alpha_override))
        inv = 1.0 - alpha
        return QColor(
            round(base.red() * inv + overlay.red() * alpha),
            round(base.green() * inv + overlay.green() * alpha),
            round(base.blue() * inv + overlay.blue() * alpha),
        )

    def _selected_row_fill_color(self, row: int, active: bool) -> QColor:
        """交互行色とアクティブ状態を考慮した選択行背景色を返す。"""
        fill_color, _text_color = _NoFocusItemDelegate._selection_colors(active)
        if self.alternatingRowColors() and row % 2 == 1:
            base_color = self.palette().color(QPalette.ColorRole.AlternateBase)
        else:
            base_color = self.palette().color(QPalette.ColorRole.Base)
        effective_alpha = max(fill_color.alphaF() * 1.35, 0.18 if is_dark() else 0.50)
        blended = self._blend_colors(base_color, fill_color, effective_alpha)
        blended.setAlpha(255)
        return blended

    def mousePressEvent(self, event) -> None:  # type: ignore[override]
        """一覧をクリックしたら ↑↓ を奪う入力系ウィジェットのフォーカスを外す。

        一覧テーブルは NoFocus なのでクリックしてもフォーカスが移らない。
        Batch Export / Quick Presets のリスト等にフォーカスが残ったままだと、
        ウィンドウ側の ↑↓ 行移動がそちらへ吸われて効かなくなるため、ここで解放する。
        """
        _release_navigation_blocking_focus()
        super().mousePressEvent(event)

    def paintEvent(self, event) -> None:  # type: ignore[override]
        """選択行の上下ラインと帯背景を追加で描画する。"""
        selection_model = self.selectionModel()
        if selection_model is not None:
            rows = selection_model.selectedRows()
            if rows:
                active = self.window().isActiveWindow() if self.window() is not None else False
                painter = QPainter(self.viewport())
                painter.setPen(Qt.PenStyle.NoPen)
                max_x = max(0, self.viewport().width() - 1)
                for model_index in rows:
                    row = model_index.row()
                    if row < 0:
                        continue
                    top = self.rowViewportPosition(row)
                    if top < 0:
                        continue
                    painter.setBrush(self._selected_row_fill_color(row, active))
                    painter.drawRect(0, top, max_x, self.rowHeight(row))
                painter.end()
        super().paintEvent(event)
        if selection_model is None:
            return
        rows = selection_model.selectedRows()
        if not rows:
            return
        line_color = QColor("#7fc7f3") if is_dark() else QColor("#67b7ee")
        max_x = max(0, self.viewport().width() - 1)
        painter = QPainter(self.viewport())
        painter.setPen(line_color)
        active = self.window().isActiveWindow() if self.window() is not None else False
        for model_index in rows:
            row = model_index.row()
            if row < 0:
                continue
            top = self.rowViewportPosition(row)
            if top < 0:
                continue
            bottom = top + self.rowHeight(row) - 1
            painter.drawLine(0, top, max_x, top)
            painter.drawLine(0, bottom, max_x, bottom)
        painter.end()


class _NoFocusItemDelegate(QStyledItemDelegate):
    def __init__(self, parent=None) -> None:
        super().__init__(parent)
        # 開いているエディタ（複数になり得る）と、それが担当するセルの永続インデックス。
        # 値は (永続インデックス, 生成時のセル矩形)
        self._open_editors: List[Tuple[QLineEdit, QPersistentModelIndex, QRect]] = []
        # 取り残されたエディタを定期的に掃除する（原因を問わない最後の砦）。
        self._sweep_timer = QTimer(self)
        self._sweep_timer.setInterval(500)
        self._sweep_timer.timeout.connect(self._sweep_stale_editors)
        self._sweep_timer.start()

    def _view(self) -> Optional[QAbstractItemView]:
        view = self.parent()
        return view if isinstance(view, QAbstractItemView) else None

    def createEditor(self, parent, option, index):  # type: ignore[override]
        # Song / Mapper / Author のテキスト列は、文字を選択してコピーできるよう
        # 読み取り専用の QLineEdit エディタを表示する。それ以外の列は編集不可。
        if index.column() in (_COL_SONG, _COL_MAPPER, _COL_AUTHOR):
            # 前のエディタが残っている場合は先に閉じる（重なって取り残されるのを防ぐ）
            self.close_open_editors()
            editor = QLineEdit(parent)
            editor.setReadOnly(True)
            editor.setFrame(False)
            # 読み取り専用 QLineEdit は editingFinished がフォーカスアウトで
            # 発火しないことがあるため、FocusOut を直接拾ってエディタを閉じる。
            editor.installEventFilter(self)
            view = self._view()
            cell_rect = view.visualRect(index) if view is not None else QRect()
            self._open_editors.append((editor, QPersistentModelIndex(index), cell_rect))
            editor.destroyed.connect(lambda *_, e=editor: self._forget_editor(e))
            return editor
        return None

    def _forget_editor(self, editor) -> None:
        self._open_editors = [t for t in self._open_editors if t[0] is not editor]

    def _destroy_editor(self, editor) -> None:
        """エディタを閉じ、ビューが閉じられなかった場合は直接破棄する。

        QAbstractItemView.closeEditor() は、そのエディタとセルの対応を見失っていると
        警告を出して何もせずに戻る（＝エディタが残り、ビューは EditingState のまま
        固まって以降どのセルもダブルクリックで開けなくなる）。そのため破棄後に
        状態も明示的に戻す。
        """
        view = self._view()
        try:
            self.closeEditor.emit(editor, QAbstractItemDelegate.EndEditHint.NoHint)
            if editor.isVisible():
                editor.removeEventFilter(self)
                editor.hide()
                editor.setParent(None)
                editor.deleteLater()
        except RuntimeError:
            pass  # 既に C++ 側が破棄済み
        self._forget_editor(editor)
        if view is not None and view.state() == QAbstractItemView.State.EditingState:
            view.setState(QAbstractItemView.State.NoState)

    def close_open_editors(self) -> None:
        """開いている編集エディタをすべて閉じる。"""
        for entry in list(self._open_editors):
            self._destroy_editor(entry[0])
        self._open_editors = []

    def _sweep_stale_editors(self) -> None:
        """ビューポート上に残っている読み取り専用エディタを掃除する。

        このエディタは「文字を選択してコピーする」ためだけに存在するので、
        担当セルを失った / 表示位置がセルとずれた / フォーカスを持っていない
        ものは残っていてはいけない。どの経路で取り残されてもここで回収する。
        """
        view = self._view()
        if view is None:
            return
        try:
            viewport = view.viewport()
            if viewport is None:
                return
            known = {id(e): (i, r) for e, i, r in self._open_editors}
            for child in viewport.findChildren(QLineEdit):
                if not child.isVisible():
                    continue
                entry = known.get(id(child))
                if entry is None:
                    self._destroy_editor(child)  # 管理外＝取り残し
                    continue
                index, cell_rect = entry
                if not index.isValid():
                    self._destroy_editor(child)  # 行が作り直された
                    continue
                # QPersistentModelIndex から QModelIndex は直接作れないため、
                # モデルへ問い合わせて現在の QModelIndex を取り直す。
                model = view.model()
                if model is None:
                    self._destroy_editor(child)
                    continue
                current_index = model.index(index.row(), index.column(), index.parent())
                if view.visualRect(current_index) != cell_rect:
                    self._destroy_editor(child)  # 並べ替え・スクロール等でセルが動いた
                    continue
                window = child.window()
                if window is not None and window.focusWidget() is not child:
                    self._destroy_editor(child)  # フォーカスを失っている
        except RuntimeError:
            pass

    def eventFilter(self, obj, event) -> bool:  # type: ignore[override]
        if isinstance(obj, QLineEdit) and event.type() == QEvent.Type.FocusOut:
            self._destroy_editor(obj)
            return False
        # テーブルは NoFocus なので、他のセルをクリックしてもエディタは
        # フォーカスを失わない（＝閉じない）。ビューポートへのクリックで閉じる。
        if event.type() == QEvent.Type.MouseButtonPress and self._open_editors:
            view = self._view()
            if view is not None and obj is view.viewport():
                self.close_open_editors()
        return super().eventFilter(obj, event)

    def setEditorData(self, editor, index):  # type: ignore[override]
        if isinstance(editor, QLineEdit):
            editor.setText(str(index.data(Qt.ItemDataRole.DisplayRole) or ""))
            editor.selectAll()
        else:
            super().setEditorData(editor, index)

    def setModelData(self, editor, model, index):  # type: ignore[override]
        # 読み取り専用エディタなので、値の書き戻しは行わない。
        return

    @staticmethod
    def _selection_colors(active: bool) -> tuple[QColor, QColor]:
        """アクティブ/非アクティブ時の選択セル配色を返す。"""
        if is_dark():
            if active:
                return QColor(127, 199, 243, 36), QColor("#e6f4ff")
            return QColor(142, 207, 246, 46), QColor("#f2f8ff")
        if active:
            return QColor(103, 183, 238, 31), QColor("#0f172a")
        return QColor(123, 196, 246, 41), QColor("#0f172a")

    @staticmethod
    def _paint_cell_text(
        painter: QPainter,
        option: QStyleOptionViewItem,
        index,
        text_color: QColor,
        *,
        left_padding: int = 4,
    ) -> None:
        """セルの表示文字列を alignment と余白付きで描画する。"""
        font_data = index.data(Qt.ItemDataRole.FontRole)
        if isinstance(font_data, QFont):
            painter.setFont(font_data)
        else:
            painter.setFont(painter.font())

        painter.setPen(text_color)
        display_text = str(index.data(Qt.ItemDataRole.DisplayRole) or "")
        alignment_data = index.data(Qt.ItemDataRole.TextAlignmentRole)
        if alignment_data is None:
            alignment = int(Qt.AlignmentFlag.AlignLeft | Qt.AlignmentFlag.AlignVCenter)
        else:
            alignment = int(alignment_data)
        text_rect = option.rect.adjusted(left_padding, 0, -4, 0)  # type: ignore[attr-defined]
        painter.drawText(text_rect, alignment, display_text)

    @staticmethod
    def _resolved_selection_fill(option: QStyleOptionViewItem, index, active: bool) -> QColor:
        """行ごとのカスタム選択色があればそれを優先して返す。"""
        widget = getattr(option, "widget", None)
        resolver = getattr(widget, "_selected_row_fill_color", None)
        if callable(resolver):
            resolved = resolver(index.row(), active)
            if isinstance(resolved, QColor):
                return resolved
        fill, _text_color = _NoFocusItemDelegate._selection_colors(active)
        return fill

    def paint(self, painter, option, index):  # type: ignore[override]
        """フォーカス枠を出さずに選択背景と文字色を整えて描画する。"""
        opt = QStyleOptionViewItem(option)
        selected = bool(opt.state & QStyle.StateFlag.State_Selected)  # type: ignore[attr-defined]
        active = bool(opt.state & QStyle.StateFlag.State_Active)  # type: ignore[attr-defined]
        background_brush = index.data(Qt.ItemDataRole.BackgroundRole)
        foreground_brush = index.data(Qt.ItemDataRole.ForegroundRole)
        marker_color = index.data(Qt.ItemDataRole.UserRole + 101)
        text_color = opt.palette.color(QPalette.ColorRole.Text)  # type: ignore[attr-defined]
        if selected:
            fill = self._resolved_selection_fill(opt, index, active)
            _unused_fill, text_color = self._selection_colors(active)
        else:
            fill = None
            if hasattr(foreground_brush, "color"):
                text_color = foreground_brush.color()

        painter.save()
        if hasattr(background_brush, "style") and background_brush.style() != Qt.BrushStyle.NoBrush:
            painter.fillRect(opt.rect, background_brush)  # type: ignore[arg-type]
        if fill is not None:
            painter.fillRect(opt.rect, fill)  # type: ignore[attr-defined]
        if index.column() == _COL_SONG:
            if isinstance(marker_color, QColor):
                marker_rect = opt.rect.adjusted(0, 1, 0, -1)  # type: ignore[attr-defined]
                painter.fillRect(marker_rect.x(), marker_rect.y(), 4, marker_rect.height(), marker_color)
            left_padding = 10
        else:
            left_padding = 4
        self._paint_cell_text(painter, opt, index, text_color, left_padding=left_padding)
        painter.restore()


class _NoEditItemDelegate(QStyledItemDelegate):
    """ダブルクリックでも編集エディタを出さないデリゲート。"""

    def createEditor(self, parent, option, index):  # type: ignore[override]
        return None


class _TransparentSelectionItemDelegate(QStyledItemDelegate):
    def createEditor(self, parent, option, index):  # type: ignore[override]
        return None

    def paint(self, painter, option, index):  # type: ignore[override]
        """透明寄りの選択背景でシンプルにセルを描画する。"""
        opt = QStyleOptionViewItem(option)
        selected = bool(opt.state & QStyle.StateFlag.State_Selected)  # type: ignore[attr-defined]
        active = bool(opt.state & QStyle.StateFlag.State_Active)  # type: ignore[attr-defined]
        background_brush = index.data(Qt.ItemDataRole.BackgroundRole)
        foreground_brush = index.data(Qt.ItemDataRole.ForegroundRole)
        text_color = opt.palette.color(QPalette.ColorRole.Text)  # type: ignore[attr-defined]
        if selected:
            fill, text_color = _NoFocusItemDelegate._selection_colors(active)
        else:
            fill = None
            if hasattr(foreground_brush, "color"):
                text_color = foreground_brush.color()

        painter.save()
        if hasattr(background_brush, "style") and background_brush.style() != Qt.BrushStyle.NoBrush:
            painter.fillRect(opt.rect, background_brush)  # type: ignore[arg-type]
        if fill is not None:
            painter.fillRect(opt.rect, fill)  # type: ignore[attr-defined]
        _NoFocusItemDelegate._paint_cell_text(painter, opt, index, text_color)
        painter.restore()


class _PercentageBarDelegate(QStyledItemDelegate):
    def __init__(
        self,
        parent: Optional[QWidget] = None,
        max_value: float = 100.0,
        gradient_min: float = 0.0,
        dark_text_on_bar: Optional[str] = "#3333FF",
        dark_text_off_bar: Optional[str] = "#4499FF",
        light_text_on_bar: Optional[str] = "#2222FF",
        light_text_off_bar: Optional[str] = "#111199",
    ) -> None:
        """割合値をバー付きで描画する delegate を初期化する。"""
        super().__init__(parent)
        self._max_value = max_value
        self._min_value = gradient_min
        self._dark_text_on_bar = dark_text_on_bar
        self._dark_text_off_bar = dark_text_off_bar
        self._light_text_on_bar = light_text_on_bar
        self._light_text_off_bar = light_text_off_bar

    def createEditor(self, parent, option, index):  # type: ignore[override]
        return None

    def _parse_value(self, value_str) -> Optional[float]:
        """表示値からバー描画用の float を抽出する。"""
        try:
            return float(str(value_str)) if value_str not in (None, "") else None
        except ValueError:
            return None

    def _bar_value(self, index) -> Optional[float]:
        """UserRole または表示文字列からバー値を解決する。"""
        user_val = index.data(Qt.ItemDataRole.UserRole)
        if user_val is not None:
            try:
                return float(user_val)
            except (TypeError, ValueError):
                pass
        return self._parse_value(index.data())

    def initStyleOption(self, option, index) -> None:  # type: ignore[override]
        """バー列用に文字配置と強調表示を調整する。"""
        super().initStyleOption(option, index)
        option.displayAlignment = Qt.AlignmentFlag.AlignLeft | Qt.AlignmentFlag.AlignVCenter
        value = self._bar_value(index)
        if value is not None and value >= self._max_value - 1e-9:
            option.font.setBold(True)

    def paint(self, painter, option, index):  # type: ignore[override]
        """セル内へ割合バーと表示文字列を重ねて描画する。"""
        opt = QStyleOptionViewItem(option)
        selected = bool(opt.state & QStyle.StateFlag.State_Selected)  # type: ignore[attr-defined]
        active = bool(opt.state & QStyle.StateFlag.State_Active)  # type: ignore[attr-defined]
        background_brush = index.data(Qt.ItemDataRole.BackgroundRole)
        if selected:
            fill, text_color = _NoFocusItemDelegate._selection_colors(active)
        else:
            fill = None
            foreground_brush = index.data(Qt.ItemDataRole.ForegroundRole)
            if hasattr(foreground_brush, "color"):
                text_color = foreground_brush.color()
            else:
                text_color = opt.palette.color(QPalette.ColorRole.Text)  # type: ignore[attr-defined]

        value = self._bar_value(index)
        painter.save()
        if hasattr(background_brush, "style") and background_brush.style() != Qt.BrushStyle.NoBrush:
            painter.fillRect(opt.rect, background_brush)  # type: ignore[arg-type]
        if fill is not None:
            painter.fillRect(opt.rect, fill)  # type: ignore[attr-defined]
        if value is None or not (self._max_value > 0):
            _NoFocusItemDelegate._paint_cell_text(painter, opt, index, text_color)
            painter.restore()
            return

        if value <= self._min_value:
            ratio = 0.0
        else:
            span = self._max_value - self._min_value
            ratio = 0.0 if span <= 0 else (value - self._min_value) / span
        ratio = max(0.0, min(1.0, ratio))

        painter.save()
        rect = opt.rect.adjusted(1, 1, -1, -1)  # type: ignore[attr-defined]
        bar_width = int(rect.width() * ratio)
        bar_rect = rect.adjusted(0, 0, bar_width - rect.width(), 0)

        if ratio <= 0.5:
            t = ratio / 0.5 if ratio > 0 else 0.0
            r = 255
            g = int(255 * t)
            b = 0
        elif ratio <= 0.8:
            t = (ratio - 0.5) / 0.3
            r = int(255 * (1.0 - t))
            g = 255
            b = 0
        else:
            t = (ratio - 0.8) / 0.2
            r = 0
            g = 255
            b = int(255 * t / 2)
        painter.fillRect(bar_rect, QColor(r, g, b if ratio > 0.8 else 0, 220))
        painter.restore()

        bar_lum = 0.299 * r + 0.587 * g + 0.114 * b
        use_dark_text = ratio >= 0.3 and bar_lum > 140
        dark = is_dark()
        text_color_str = (
            self._dark_text_on_bar if dark else self._light_text_on_bar
        ) if use_dark_text else (
            self._dark_text_off_bar if dark else self._light_text_off_bar
        )
        if text_color_str is not None:
            text_color = QColor(text_color_str)
        font_data = index.data(Qt.ItemDataRole.FontRole)
        if isinstance(font_data, QFont):
            font = QFont(font_data)
        else:
            font = QFont(painter.font())
        if value >= self._max_value - 1e-9:
            font.setBold(True)
        painter.setFont(font)
        _NoFocusItemDelegate._paint_cell_text(painter, opt, index, text_color)
        painter.restore()

# ──────────────────────────────────────────────────────────────────────────────
# ソース定数
# ──────────────────────────────────────────────────────────────────────────────
SOURCE_SS = "ScoreSaber"
SOURCE_BL = "BeatLeader"
SOURCE_ACC_RL = "AccSaber"
SOURCE_BS = "BeatSaver"
SOURCE_OPEN = "Open Playlist"
def _secondary_button_stylesheet() -> str:
    if is_crystal() and is_dark():
        # クリスタル（ダーク）: 上側を明るくした藍の水晶の面に、青緑の光の枠
        return (
            "QPushButton { background-color: qlineargradient(x1:0, y1:0, x2:0, y2:1,"
            " stop:0 #234d7c, stop:1 #12305a); color: #e4f8ff; "
            "border: 1px solid #4fa8d6; border-radius: 4px; padding: 1px 10px; }"
            "QPushButton:hover { background-color: #24538a; border-color: #8fe6ff; }"
            "QPushButton:pressed { background-color: #102848; }"
            "QPushButton:disabled { background-color: #0f2140; color: #5a7290; border-color: #23426a; }"
        )
    if is_crystal():
        return (
            "QPushButton { background-color: qlineargradient(x1:0, y1:0, x2:0, y2:1,"
            " stop:0 #ffffff, stop:0.48 #e8f6fc, stop:0.52 #d2edf8, stop:1 #c4e4f4); color: #13294f; "
            "border: 1px solid #7fc4dc; border-radius: 4px; padding: 1px 10px; }"
            "QPushButton:hover { background-color: #eef9fd; border-color: #8a7cd8; }"
            "QPushButton:pressed { background-color: #c4e2f2; }"
            "QPushButton:disabled { background-color: #eef4f8; color: #9aaec2; border-color: #cbdbe7; }"
        )
    if is_dark():
        return (
            "QPushButton { background-color: #2a2a2a; color: #f0f0f0; "
            "border: 1px solid #5a5a5a; border-radius: 4px; padding: 1px 10px; }"
            "QPushButton:hover { background-color: #353535; border-color: #7a7a7a; }"
            "QPushButton:pressed { background-color: #232323; }"
            "QPushButton:disabled { background-color: #222222; color: #888888; border-color: #4a4a4a; }"
        )
    return (
        "QPushButton { background-color: #f7f7f7; color: #111111; "
        "border: 1px solid #cfcfcf; border-radius: 8px; padding: 1px 10px; }"
        "QPushButton:hover { background-color: #ffffff; border-color: #b9cbea; }"
        "QPushButton:pressed { background-color: #ececec; }"
        "QPushButton:disabled { background-color: #f1f1f1; color: #9a9a9a; border-color: #dddddd; }"
    )


def _is_windows_light_app_light() -> bool:
    """Windows の配色設定がライト側かを簡易判定する（ネイティブのライト描画のときだけ True）。

    クリスタルは全体の QSS でボタンを描くので、ライト土台でも False にする。
    """
    return not is_dark() and not is_crystal() and not detect_system_dark()

# ステータス表示
STATUS_CLEARED = "✔"
STATUS_NF = "⚠NF"
STATUS_WARN = "⚠"    # NF 以外のモディファイアによる未公認クリア
STATUS_UNPLAYED = "✖"

# 難易度の表示順
_DIFF_ORDER: Dict[str, int] = {"Easy": 1, "Normal": 2, "Hard": 3, "Expert": 4, "ExpertPlus": 5}

# Highest Diff Only 時のモード優先順 (2S > 1S > NA > 90° > 360° > LAW)
_MODE_ORDER: Dict[str, int] = {
    "Standard":  6,   # 2S
    "OneSaber":  5,   # 1S
    "NoArrows":  4,   # NA
    "90Degree":  3,   # 90°
    "360Degree": 2,   # 360°
    "Lawless":   1,   # LAW
}

_CACHE_DIR = BASE_DIR / "cache"
_COVER_CACHE_DIR = _CACHE_DIR / "covers"
# 入っている譜面フォルダについて自分で計算したハッシュ（SongHashData.dat に無い・古いもの）
_INSTALLED_HASH_STORE = _CACHE_DIR / "installed_level_hashes.json"


# ──────────────────────────────────────────────────────────────────────────
# ローカルキャッシュ / 永続設定ヘルパ
# 画面の即応性を保つため、軽量な設定とサムネイルをここで扱う。
# ──────────────────────────────────────────────────────────────────────────


def _cover_cache_path(url: str) -> Path:
    """カバー URL に対応するローカルキャッシュパスを返す。"""
    digest = hashlib.sha1(url.encode("utf-8")).hexdigest()
    return _COVER_CACHE_DIR / f"{digest}.img"


def _read_cover_cache(url: str) -> Optional[bytes]:
    """カバー画像のローカルキャッシュを読み込む。"""
    if not url:
        return None
    try:
        path = _cover_cache_path(url)
        if not path.exists():
            return None
        data = path.read_bytes()
        return data or None
    except Exception:
        return None


def _write_cover_cache(url: str, data: bytes) -> None:
    """カバー画像 bytes をローカルキャッシュへ保存する。"""
    if not url or not data:
        return
    try:
        _COVER_CACHE_DIR.mkdir(parents=True, exist_ok=True)
        path = _cover_cache_path(url)
        tmp_path = path.with_suffix(path.suffix + ".tmp")
        tmp_path.write_bytes(data)
        tmp_path.replace(path)
    except Exception:
        pass


def load_playlist_export_dir() -> str:
    """前回のプレイリスト出力先フォルダを読み込む。"""
    return _load_playlist_export_dir_setting()


def save_playlist_export_dir(folder: str) -> None:
    """プレイリスト出力先フォルダを保存する。"""
    _save_playlist_export_dir_setting(folder)


def load_beatsaber_dir() -> str:
    """前回保存した Beat Saber フォルダを読み込む。"""
    return _load_beatsaber_dir_setting()


def save_beatsaber_dir(folder: str) -> None:
    """Beat Saber フォルダを保存する。"""
    _save_beatsaber_dir_setting(folder)


def load_playlist_batch_configs() -> List["_BatchConfig"]:
    """保存済みの Batch Export 設定を読み込む。"""
    return list(_load_playlist_batch_configs())


def load_enabled_playlist_batch_configs() -> List["_BatchConfig"]:
    """有効化されている Batch Export 設定だけを返す。"""
    return list(_load_enabled_playlist_batch_configs())


# ──────────────────────────────────────────────────────────────────────────
# バッチエクスポート実行
# 複数ソースのロード、フィルタ適用、bplist 書き出しを一括で担当する。
# ──────────────────────────────────────────────────────────────────────────


def export_playlist_configs(
    steam_id: Optional[str],
    configs: List["_BatchConfig"],
    folder_path: Path,
    progress: Optional[Callable[[int, int, str], None]] = None,
    covers: Optional[Dict[str, str]] = None,
) -> Tuple[List[str], List[str]]:
    """指定された Batch Export 設定を使って同期的にプレイリストを書き出す。"""
    has_ss = any(config.source == "ss" for config in configs)
    has_bl = any(config.source == "bl" for config in configs)
    has_rl = any(config.source == "rl" for config in configs)
    bs_configs = [config for config in configs if config.source == "bs"]
    needs_mapper_counts = any(
        config.mapper_played_min > 0 or config.sort_mode in ("bl_mapper_played_desc", "bl_mapper_played_asc")
        for config in configs
    )

    # 出力の途中で選択が変わっても、一覧・列・名前の方式がずれないよう最初に決める
    pp_mode = ss_realm.load_mode()
    ss_missing = has_ss and pp_mode == ss_realm.PPV3 and ss_realm.ppv3_cache_missing(_CACHE_DIR, steam_id)
    ss_maps: List[MapEntry] = []
    bl_maps: List[MapEntry] = []
    rl_maps: List[MapEntry] = []
    mapper_played_counts: Dict[str, int] = _load_bl_mapper_played_counts_from_cache(steam_id) if needs_mapper_counts else {}

    n_load = (1 if has_ss else 0) + (1 if has_bl else 0) + (1 if has_rl else 0) + len(bs_configs)
    total = n_load + len(configs)
    step = 0

    def _emit(label: str) -> None:
        if progress is not None:
            progress(step, total, label)

    if has_ss:
        _emit("Loading SS ranked maps...")
        ss_maps = load_ss_maps(steam_id, mode=pp_mode)
        step += 1
    if has_bl:
        _emit("Loading BL ranked maps...")
        bl_maps = load_bl_maps(steam_id)
        step += 1
    if has_rl:
        _emit("Fetching AccSaber maps...")

        def _rl_prog(_done: int, _total: int, label: str) -> None:
            if progress is not None:
                progress(step, total, label)

        rl_maps = load_accsaber_reloaded_maps(steam_id, "all", on_progress=_rl_prog)
        step += 1
    folder_path.mkdir(parents=True, exist_ok=True)
    resolved_covers = covers if covers is not None else _pregenerate_covers(configs)
    saved_files: List[str] = []
    errors: List[str] = []
    service_filled: List[List[MapEntry]] = []

    for config in configs:
        _emit(f"Exporting: {config.label}...")
        if config.source not in ("bs", "ss", "bl", "rl", "acc"):
            # 以前 Open モードから追加できてしまった設定（source="pl"）。中身が無く、
            # 出力すると同じ名前の既存ファイルを空の bplist で上書きするので飛ばす。
            errors.append(f"{config.label}: Open-mode playlists can't be exported from Batch (skipped).")
            step += 1
            continue
        if config.source == "ss" and ss_missing:
            # 空や全譜面「未プレイ」の PPv3 プレイリストを書き出さない
            errors.append(f"{config.label}: " + ui_text(
                "PPv3 data has not been fetched yet. Take a snapshot first (skipped).",
                "PPv3 のデータが未取得のため、出力しませんでした。先にスナップショットを取得してください。"))
            step += 1
            continue
        try:
            if config.source == "bs":
                _emit(f"Loading BeatSaver: {config.label}...")
                if config.bs_date_mode == "none":
                    bs_from_dt = None
                    bs_to_dt = None
                    _bs_days = 0
                elif config.bs_date_mode == "dates":
                    bs_from_dt = _parse_local_date_filter(config.bs_from_date)
                    bs_to_dt = _parse_local_date_filter(config.bs_to_date, end_of_day=True)
                    _bs_days = config.bs_days
                else:
                    bs_from_dt = None
                    bs_to_dt = None
                    _bs_days = config.bs_days
                base_maps = load_beatsaver_maps(
                    steam_id=steam_id,
                    query=config.bs_query,
                    days=_bs_days,
                    min_rating=config.bs_min_rating / 100.0,
                    min_votes=config.bs_min_votes,
                    max_maps=config.bs_max_maps,
                    from_dt=bs_from_dt,
                    to_dt=bs_to_dt,
                    unranked_only=config.bs_unranked_only,
                    exclude_ai=config.bs_exclude_ai,
                )
                step += 1
            else:
                base_maps = {"ss": ss_maps, "bl": bl_maps, "rl": rl_maps, "acc": rl_maps}.get(config.source, [])
            # SS / BL / AccSaber の列（ss_player_pp・FC・Miss など）で並べる設定は、列の値を先に埋める。
            # 埋めないと全部 0 になり、出力が曲名順になっていた（画面では埋めてから並べている）。
            # list そのものを覚える（id() は捨てた list の番号が使い回されることがある）
            needs_fill = config.sort_mode.startswith(("ss_", "bl_", "rl_", "acc_", "fc_", "mods_", "njs_", "nps_", "bpm_")) or (
                config.source in ("rl", "acc") and config.sort_mode.startswith("status_"))
            if needs_fill and not any(
                base_maps is filled for filled in service_filled
            ):
                _refresh_snapshot_entries_service_columns(base_maps, steam_id, pp_mode)
                service_filled.append(base_maps)
            maps = _apply_config_filter(list(base_maps), config, mapper_played_counts)
            _write_config_files(maps, config, folder_path, saved_files, errors, resolved_covers, pp_mode)
        except Exception as exc:
            errors.append(f"{config.label}: {exc}")
        step += 1

    return saved_files, errors


def export_all_playlist_batches(
    steam_id: Optional[str],
    folder_path: Path,
    progress: Optional[Callable[[int, int, str], None]] = None,
) -> Tuple[List[str], List[str]]:
    """有効な Batch Export 設定をすべて使って同期的にプレイリストを書き出す。"""
    configs = load_enabled_playlist_batch_configs()
    if not configs:
        return [], []
    return export_playlist_configs(steam_id, configs, folder_path, progress=progress)


def show_bplist_covers_dialog(
    parent: Optional[QWidget],
    title: str,
    folder: str,
    filenames: List[str],
    errors: List[str],
) -> None:
    """保存済み .bplist ファイルのカバー画像をサムネイルグリッドで表示する。"""
    import base64 as _b64

    dlg = QDialog(parent)
    title_en, title_ja = _localize_covers_title(title)
    if title.startswith("Export Complete"):
        set_window_title(dlg, "Export Complete", "出力完了")
    else:
        set_window_title(dlg, title_en, title_ja)
    dlg.resize(720, 540)

    outer = QVBoxLayout(dlg)
    outer.setSpacing(8)
    outer.setContentsMargins(12, 12, 12, 12)

    title_lbl = make_label(title_en, title_ja)
    title_lbl.setStyleSheet("font-weight: bold; font-size: 13px;")
    outer.addWidget(title_lbl)

    folder_row = QHBoxLayout()
    summary_lbl = make_label(
        f"{len(filenames)} file(s) saved to:  {folder}",
        f"{len(filenames)} 個のファイルを保存しました:  {folder}",
    )
    summary_lbl.setWordWrap(True)
    folder_row.addWidget(summary_lbl, 1)
    btn_open_folder = QPushButton()
    set_text(btn_open_folder, "Open Folder", "フォルダを開く")
    btn_open_folder.setFixedWidth(100)
    btn_open_folder.clicked.connect(lambda: QDesktopServices.openUrl(QUrl.fromLocalFile(folder)))
    folder_row.addWidget(btn_open_folder)
    outer.addLayout(folder_row)

    scroll = QScrollArea()
    scroll.setWidgetResizable(True)
    scroll.setHorizontalScrollBarPolicy(Qt.ScrollBarPolicy.ScrollBarAlwaysOff)
    grid_widget = QWidget()
    grid = QGridLayout(grid_widget)
    grid.setSpacing(10)
    grid.setContentsMargins(8, 8, 8, 8)
    scroll.setWidget(grid_widget)

    cols = 5
    thumb = 100

    for idx, fname in enumerate(filenames):
        fpath = Path(folder) / fname
        pm = QPixmap()
        try:
            data = json.loads(fpath.read_text(encoding="utf-8"))
            img_data = data.get("image", "")
            if img_data.startswith("data:"):
                raw = _b64.b64decode(img_data.split(",", 1)[1])
                pm.loadFromData(raw)
        except Exception:
            pass

        img_lbl = QLabel()
        if not pm.isNull():
            img_lbl.setPixmap(
                pm.scaled(
                    thumb,
                    thumb,
                    Qt.AspectRatioMode.KeepAspectRatio,
                    Qt.TransformationMode.SmoothTransformation,
                )
            )
        else:
            set_text(img_lbl, "(no image)", "（画像なし）")
        img_lbl.setAlignment(Qt.AlignmentFlag.AlignCenter)
        img_lbl.setFixedSize(thumb + 4, thumb + 4)
        img_lbl.setStyleSheet("border: 1px solid #555; background: #1a1a1a;")

        short = fname if len(fname) <= 16 else fname[:7] + "…" + fname[-7:]
        name_lbl = QLabel(short)
        name_lbl.setAlignment(Qt.AlignmentFlag.AlignCenter)
        name_lbl.setWordWrap(True)
        name_lbl.setMaximumWidth(thumb + 4)
        name_lbl.setToolTip(fname)

        cell = QWidget()
        cell_layout = QVBoxLayout(cell)
        cell_layout.setSpacing(2)
        cell_layout.setContentsMargins(0, 0, 0, 0)
        cell_layout.addWidget(img_lbl)
        cell_layout.addWidget(name_lbl)

        row, col = divmod(idx, cols)
        grid.addWidget(cell, row, col)

    outer.addWidget(scroll, 1)

    if errors:
        err_lbl = make_label("Errors:\n" + "\n".join(errors[:10]), "エラー:\n" + "\n".join(errors[:10]))
        err_lbl.setStyleSheet("color: #ff6666;")
        err_lbl.setWordWrap(True)
        outer.addWidget(err_lbl)

    btn_row = QHBoxLayout()
    btn_row.addStretch()
    btn_ok = QPushButton("OK")
    btn_ok.setDefault(True)
    btn_ok.clicked.connect(dlg.accept)
    btn_row.addWidget(btn_ok)
    outer.addLayout(btn_row)

    dlg.exec()


def _format_cache_timestamp_local(value: str) -> str:
    """キャッシュ時刻文字列をローカル時刻の見やすい表示へ変換する。"""
    if not value:
        return "Never"
    try:
        dt_utc = datetime.fromisoformat(value.rstrip("Z")).replace(tzinfo=timezone.utc)
    except ValueError:
        return value
    return dt_utc.astimezone().strftime("%Y-%m-%d %H:%M")


def show_bl_mapper_top_dialog(parent: Optional[QWidget], cache_data: dict, limit: Optional[int] = None) -> str:
    """Mapper Played 一覧ダイアログを開き、選ばれた更新操作を返す。"""
    dlg = QDialog(parent)
    dlg.setWindowTitle("BeatLeader Mapper List")
    dlg.resize(640, 750)

    layout = QVBoxLayout(dlg)
    layout.setSpacing(8)
    layout.setContentsMargins(12, 12, 12, 12)

    fetched_at = _format_cache_timestamp_local(str(cache_data.get("fetched_at") or ""))
    total_maps = int(cache_data.get("total_played_maps") or cache_data.get("total_ranked_played_maps") or 0)
    unique_mappers = int(cache_data.get("unique_mappers") or 0)
    unknown_maps = int(cache_data.get("unknown_maps") or 0)
    visible_limit = max(1, limit) if limit is not None else unique_mappers
    title_label = QLabel(
        f"Showing {min(unique_mappers, visible_limit):,} / {unique_mappers:,} mappers from BeatLeader best-score cache\n"
        f"Fetched: {fetched_at}   Unique mappers: {unique_mappers:,}   Played maps: {total_maps:,}   Unknown: {unknown_maps:,}"
    )
    title_label.setWordWrap(True)
    title_label.setStyleSheet("font-weight: 600;")
    layout.addWidget(title_label)

    filter_row = QHBoxLayout()
    filter_row.setSpacing(6)
    filter_row.addWidget(make_label("Filter:", "絞り込み:"))
    filter_edit = QLineEdit(dlg)
    set_placeholder(filter_edit, "Filter mapper names...", "マッパー名で絞り込み...")
    filter_row.addWidget(filter_edit, 1)
    layout.addLayout(filter_row)

    table = QTableWidget(dlg)
    table.setColumnCount(3)
    table.setHorizontalHeaderLabels(["#", "Mapper", "Played"])
    table.verticalHeader().setVisible(False)
    table.setEditTriggers(QAbstractItemView.EditTrigger.NoEditTriggers)
    table.setSelectionBehavior(QAbstractItemView.SelectionBehavior.SelectRows)
    table.setSelectionMode(QAbstractItemView.SelectionMode.SingleSelection)
    table.setAlternatingRowColors(True)
    table.horizontalHeader().setSectionResizeMode(0, QHeaderView.ResizeMode.ResizeToContents)
    table.horizontalHeader().setSectionResizeMode(1, QHeaderView.ResizeMode.Stretch)
    table.horizontalHeader().setSectionResizeMode(2, QHeaderView.ResizeMode.ResizeToContents)

    sorted_rows_all = sorted(
        ((str(mapper), int(count)) for mapper, count in (cache_data.get("counts") or {}).items()),
        key=lambda kv: (-kv[1], kv[0].lower()),
    )
    played_total_label = QLabel(dlg)
    played_total_label.setAlignment(Qt.AlignmentFlag.AlignLeft | Qt.AlignmentFlag.AlignVCenter)

    def _apply_mapper_rows() -> None:
        keyword = filter_edit.text().strip().lower()
        visible_rows = []
        for mapper_name, count_value in sorted_rows_all:
            if keyword and keyword not in mapper_name.lower():
                continue
            visible_rows.append((mapper_name, count_value))
        if limit is not None:
            visible_rows = visible_rows[: max(1, limit)]
        table.setRowCount(len(visible_rows))
        for row, (mapper_name, count_value) in enumerate(visible_rows, start=1):
            rank_item = _NumItem(str(row), float(row))
            rank_item.setTextAlignment(_ALIGN_RIGHT)
            mapper_item = QTableWidgetItem(mapper_name)
            played_item = _NumItem(f"{count_value:,}", float(count_value))
            played_item.setTextAlignment(_ALIGN_RIGHT)
            table.setItem(row - 1, 0, rank_item)
            table.setItem(row - 1, 1, mapper_item)
            table.setItem(row - 1, 2, played_item)
        summary_count = len(visible_rows)
        played_total = sum(count_value for _mapper_name, count_value in visible_rows)
        set_text(
            title_label,
            f"Showing {summary_count:,} / {unique_mappers:,} mappers from BeatLeader best-score cache\n"
            f"Fetched: {fetched_at}   Unique mappers: {unique_mappers:,}   Played maps: {total_maps:,}   Unknown: {unknown_maps:,}",
            f"BeatLeader のベストスコアのキャッシュから {summary_count:,} / {unique_mappers:,} マッパーを表示\n"
            f"取得: {fetched_at}   マッパー数: {unique_mappers:,}   プレイしたマップ: {total_maps:,}   不明: {unknown_maps:,}",
        )
        set_text(played_total_label, f"Played Total: {played_total:,}", f"プレイ数の合計: {played_total:,}")

    filter_edit.textChanged.connect(lambda _text: _apply_mapper_rows())
    _apply_mapper_rows()
    layout.addWidget(table, 1)

    result = {"action": "close"}
    button_row = QHBoxLayout()
    button_row.addWidget(played_total_label)
    button_row.addStretch()
    btn_refresh_since = QPushButton()
    set_text(btn_refresh_since, "Load New", "新着を読み込み")
    set_tooltip(
        btn_refresh_since,
        "Load only BeatLeader data newer than the last cache date",
        "前回のキャッシュ日時以降の BeatLeader データのみを追加で読み込みます",
    )
    btn_full = QPushButton()
    set_text(btn_full, "Load All", "すべて読み込み")
    set_tooltip(
        btn_full,
        "Reload all BeatLeader data and rebuild the counts",
        "BeatLeader データを先頭からすべて再読み込みし、集計を再作成します",
    )
    btn_close = QPushButton()
    set_text(btn_close, "Close", "閉じる")
    set_tooltip(btn_close, "Close the Mapper List dialog", "Mapper List ダイアログを閉じます")
    btn_close.setDefault(True)

    def _set_action(action: str) -> None:
        result["action"] = action
        dlg.accept()

    btn_refresh_since.clicked.connect(lambda: _set_action("since"))
    btn_full.clicked.connect(lambda: _set_action("full"))
    btn_close.clicked.connect(dlg.accept)
    button_row.addWidget(btn_refresh_since)
    button_row.addWidget(btn_full)
    button_row.addWidget(btn_close)
    layout.addLayout(button_row)

    dlg.exec()
    return str(result.get("action") or "close")


# ──────────────────────────────────────────────────────────────────────────────
# データクラス
# ──────────────────────────────────────────────────────────────────────────────

@dataclass
class MapEntry:
    """プレイリスト画面の 1 行を表す。"""
    song_name: str
    song_author: str
    mapper: str
    song_hash: str          # 大文字ハッシュ
    difficulty: str         # ExpertPlus など
    mode: str               # Standard など
    stars: float
    max_pp: float           # SS: maxPP (多くは 0), BL: 0 (starsを代替使用)
    player_pp: float        # プレイヤーの取得 PP (0 = 未プレイ)
    cleared: bool           # NF/SS/NA なしクリア済み（modifiers.classify_play が "clear"）
    nf_clear: bool          # プレイ済みだがクリアではない（NF / SS / NA 付き）。cleared=False の場合
    player_acc: float       # プレイヤーの精度 % (0 = 未プレイ)
    player_rank: int        # プレイヤーのランク (0 = 未プレイ)
    leaderboard_id: str     # SS: leaderboard id, BL: map id
    source: str             # "scoresaber" | "beatleader" | "open"
    acc_category: str = ""  # AccSaber / AccSaber Reloaded のカテゴリ (true/standard/tech)
    acc_rl_ap: float = 0.0  # AccSaber Reloaded AP (0 = 未取得 / 未プレイ)
    acc_complexity: float = 0.0  # AccSaber / AccSaber Reloaded の Complexity
    player_mods: str = ""   # 実際に使用したモディファイア文字列 (例: "NF", "SC", "NF,SC")
    full_combo: bool = False  # フルコンボ達成済み
    score_source: str = ""  # スコア表示元: "BL" | "SS" | "AS" | ""
    duration_seconds: int = 0  # 譜面時間 (秒)
    played_at_ts: int = 0  # プレイ日時 (Unix秒)
    source_date_ts: int = 0  # ソース側の日付 (Ranked / Published など)
    pending: bool = False
    beatsaver_key: str = ""
    beatsaver_cover_url: str = ""
    beatsaver_preview_url: str = ""
    beatsaver_page_url: str = ""
    beatsaver_download_url: str = ""
    beatsaver_rating: float = 0.0
    beatsaver_votes: int = 0
    beatsaver_upvotes: int = 0
    beatsaver_downvotes: int = 0
    beatsaver_uploaded_ts: int = 0
    beatsaver_description: str = ""
    beatsaver_curated: bool = False
    beatsaver_verified_mapper: bool = False
    beatleader_page_url: str = ""
    beatleader_replay_url: str = ""
    beatleader_global1_replay_url: str = ""
    beatleader_local1_replay_url: str = ""
    beatleader_attempts: int = 0
    beatleader_replays_watched: int = 0
    ss_stats: Optional[dict] = None
    bl_stats: Optional[dict] = None
    rl_stats: Optional[dict] = None
    ss_stars: float = 0.0
    ss_player_pp: float = 0.0
    ss_player_acc: float = 0.0
    ss_player_rank: int = 0
    ss_played_at_ts: int = 0
    ss_leaderboard_id: str = ""
    bl_stars: float = 0.0
    bl_player_pp: float = 0.0
    bl_player_acc: float = 0.0
    bl_player_rank: int = 0
    bl_played_at_ts: int = 0
    bl_leaderboard_id: str = ""
    acc_category_value: str = ""
    acc_complexity_value: float = 0.0
    acc_player_acc: float = 0.0
    acc_player_rank_value: int = 0
    acc_ap_value: float = 0.0
    acc_played_at_ts: int = 0
    rl_category_value: str = ""
    rl_complexity_value: float = 0.0
    rl_player_acc: float = 0.0
    rl_player_rank_value: int = 0
    rl_ap_value: float = 0.0
    rl_played_at_ts: int = 0
    # Display-only fallbacks (e.g. missing difficulty → ExpertPlus) are not map data.
    memo_chart_known: bool = True
    njs: Optional[float] = None
    nps: Optional[float] = None
    bpm: Optional[float] = None

    @property
    def status_str(self) -> str:
        """一覧表示用のステータス文字列を返す。"""
        return self.status_text(self.cleared, self.nf_clear, self.player_mods)

    def status_text(self, cleared, nf_clear, mods):
        queued_suffix = "[Q]" if self.pending else ""
        if cleared:
            return f"{STATUS_CLEARED}{queued_suffix}"
        if nf_clear:
            if not mods or "NF" in parse_modifiers(mods):
                return f"{STATUS_NF}{queued_suffix}"
            # SS / NA など、NF 以外の修飾子でクリアにならない場合
            return f"{STATUS_WARN}{mods}{queued_suffix}"
        return f"{STATUS_UNPLAYED}{queued_suffix}"

    @property
    def sort_stars(self) -> float:
        """ソート時に使用する星数値を返す。"""
        return self.stars

    @property
    def played(self) -> bool:
        """プレイ済み判定を真偽値で返す。"""
        return self.cleared or self.nf_clear

    @property
    def display_song_name(self) -> str:
        """画面表示に使う曲名を返す。"""
        return self.song_name

    @property
    def beatleader_success_rate(self) -> float:
        """BeatLeader の replay 視聴率を百分率で返す。"""
        if self.beatleader_attempts <= 0:
            return 0.0
        return self.beatleader_replays_watched / self.beatleader_attempts * 100.0

    def to_dict(self) -> dict:
        """永続化用に MapEntry を辞書化する。"""
        values = self.__dict__
        return {name: values[name] for name in _ENTRY_FIELDS}

    @classmethod
    def from_dict(cls, data: dict) -> "MapEntry":
        """保存済み辞書から MapEntry を復元する。"""
        fields = {key: value for key, value in data.items() if key in _ENTRY_FIELDS}
        fields.setdefault("memo_chart_known", False)  # Legacy snapshots lack provenance.
        return cls(**fields)


#: MapEntry の項目名（定義順）。一覧の全行で使用するため、1 行ごとに作り直さない
_ENTRY_FIELDS: Dict[str, None] = dict.fromkeys(MapEntry.__dataclass_fields__)
#: 各サービスの列を埋めるときに変わる項目。これ以外が変わった行は、行全体を描き直す
_SERVICE_FIELDS = frozenset(
    name for name in _ENTRY_FIELDS if name.startswith(("ss_", "bl_", "rl_", "beatleader_"))
) | {
    "acc_category_value", "acc_complexity_value", "acc_player_acc", "acc_player_rank_value", "acc_ap_value",
    "njs", "nps", "bpm", "acc_played_at_ts", "stars", "max_pp", "player_pp",
}
#: 列を埋めている間に、譜面の選択や BeatSaver の情報の取得で画面側が補う項目。空の値では上書きしない
_UI_FILLED_FIELDS = frozenset(
    name for name in _ENTRY_FIELDS if name.startswith("beatsaver_") or name.endswith("_url")
) | {"leaderboard_id", "song_author", "mapper", "njs", "nps", "bpm"}
_REPLAY_URL_FIELDS = tuple(name for name in _ENTRY_FIELDS if name.endswith("_replay_url"))


def _same_charts(before: List[MapEntry], after: List[MapEntry]) -> bool:
    """2 つの一覧が、同じ譜面を同じ順に並べたものか。"""
    return len(before) == len(after) and all(
        a.song_hash == b.song_hash and a.difficulty == b.difficulty and a.mode == b.mode and a.source == b.source
        for a, b in zip(before, after)
    )


def _filled_replay_urls(entries: List[MapEntry]) -> Dict[int, Dict[str, str]]:
    """選択したときに調べたリプレイのリンクを、持っている entry の分だけ返す（id(entry) → 項目名 → リンク）。"""
    filled = {}
    for entry in entries:
        values = entry.__dict__
        urls = {name: values[name] for name in _REPLAY_URL_FIELDS if values[name]}
        if urls:
            filled[id(entry)] = urls
    return filled


def _copy_changed_fields(target: MapEntry, new: MapEntry, old_urls: Optional[Dict[str, str]] = None) -> set[str]:
    """new の値を target に写し、変わった項目名を返す。

    old_urls は、列を埋め始める前からあったリプレイのリンク。順位が変わって古くなることがあるため残さない。
    """
    current, values = target.__dict__, new.__dict__
    if current == values:
        return set()
    changed = {
        name for name, value in values.items()
        if current.get(name) != value
        and (value or name not in _UI_FILLED_FIELDS or (old_urls and old_urls.get(name) == current.get(name)))
    }
    for name in changed:
        current[name] = values[name]
    return changed


# ──────────────────────────────────────────────────────────────────────────────
# ヘルパー
# ──────────────────────────────────────────────────────────────────────────────

def _diff_from_raw(raw_str: str, diff_num: int = 0) -> str:
    """SS の difficultyRaw / difficulty 番号から表示名へ変換。"""
    if raw_str:
        for pat, name in [
            ("_ExpertPlus_", "ExpertPlus"),
            ("_Expert_", "Expert"),
            ("_Hard_", "Hard"),
            ("_Normal_", "Normal"),
            ("_Easy_", "Easy"),
        ]:
            if pat in raw_str:
                return name
    _num_map = {1: "Easy", 3: "Normal", 5: "Hard", 7: "Expert", 9: "ExpertPlus"}
    return _num_map.get(diff_num, str(diff_num))


def _mode_from_gamemode(game_mode: str) -> str:
    """SoloStandard → Standard"""
    return game_mode.replace("Solo", "") if game_mode else "Standard"


def _parse_iso_datetime_to_ts(value: object) -> int:
    """ISO8601 文字列を Unix 秒へ変換する。"""
    if not isinstance(value, str) or not value:
        return 0
    try:
        dt = datetime.fromisoformat(value.replace("Z", "+00:00"))
    except ValueError:
        return 0
    if dt.tzinfo is None:
        dt = dt.replace(tzinfo=timezone.utc)
    return int(dt.timestamp())


def _parse_unix_datetime_to_ts(value: object) -> int:
    """Unix 時刻表現を int 秒へ正規化する。"""
    if value is None:
        return 0
    try:
        if isinstance(value, (int, float, str)):
            raw_value = value
        else:
            raw_value = str(value)
        return int(float(raw_value))
    except (TypeError, ValueError):
        return 0


def _parse_local_date_filter(value: object, *, end_of_day: bool = False) -> Optional[datetime]:
    """ローカル日付入力を UTC 基準 datetime へ変換する。"""
    if value is None:
        return None
    text = str(value).strip()
    if not text:
        return None
    try:
        dt = datetime.fromisoformat(text.replace("Z", "+00:00"))
    except ValueError:
        return None
    if dt.tzinfo is not None:
        return dt.astimezone(timezone.utc)
    if end_of_day:
        dt = dt.replace(hour=23, minute=59, second=59, microsecond=999999)
    else:
        dt = dt.replace(hour=0, minute=0, second=0, microsecond=0)
    return dt.astimezone().astimezone(timezone.utc)


def _apply_chart_metrics(entry: MapEntry, meta: dict) -> None:
    if entry.song_hash and str(meta.get("hash") or "").upper() == entry.song_hash.upper():
        entry.bpm = entry.bpm or _metric(meta.get("beatsaver_bpm"))
        charts = meta.get("beatsaver_charts")
        if entry.memo_chart_known and isinstance(charts, dict):
            chart = charts.get(f"{entry.mode}:{entry.difficulty}")
            if isinstance(chart, dict):
                entry.njs = _metric(entry.njs) or _metric(chart.get("njs"))
                entry.nps = _metric(entry.nps) or _metric(chart.get("nps"))


def _apply_beatsaver_meta(entry: MapEntry, meta: Optional[dict]) -> None:
    """BeatSaver metadata を entry の不足フィールドへ補完する。"""
    beatsaver_key = str(entry.beatsaver_key or (meta or {}).get("beatsaver_key") or "").strip()
    if beatsaver_key and not entry.beatsaver_key:
        entry.beatsaver_key = beatsaver_key
    if beatsaver_key:
        if not entry.beatsaver_page_url:
            entry.beatsaver_page_url = f"https://beatsaver.com/maps/{beatsaver_key}"
        if not entry.beatsaver_download_url:
            entry.beatsaver_download_url = f"https://beatsaver.com/api/download/key/{beatsaver_key}"

    if not meta:
        return

    _apply_chart_metrics(entry, meta)

    # ScoreSaber のランク情報などには曲長が無いため、BeatSaver の値で補う
    if entry.duration_seconds <= 0:
        entry.duration_seconds = int(meta.get("beatsaver_duration") or 0)
    if not entry.beatsaver_cover_url:
        entry.beatsaver_cover_url = str(meta.get("beatsaver_cover_url") or "")
    if not entry.beatsaver_preview_url:
        entry.beatsaver_preview_url = str(meta.get("beatsaver_preview_url") or "")
    if not entry.beatsaver_page_url:
        entry.beatsaver_page_url = str(meta.get("beatsaver_page_url") or "")
    if not entry.beatsaver_download_url:
        entry.beatsaver_download_url = str(meta.get("beatsaver_download_url") or "")
    if not entry.beatsaver_description:
        entry.beatsaver_description = str(meta.get("beatsaver_description") or "")
    if entry.beatsaver_uploaded_ts <= 0:
        entry.beatsaver_uploaded_ts = int(meta.get("beatsaver_uploaded_ts") or 0)
    # 保存済みの 0 票を別時点の票数で上書きしない。旧キャッシュでは 0 のキーが省略される。
    if not _beatsaver_votes_known(entry):
        total = meta.get("beatsaver_votes") or 0
        up = meta.get("beatsaver_upvotes") or 0
        down = meta.get("beatsaver_downvotes") or 0
        if _valid_vote_counts(total, up, down):
            entry.beatsaver_votes, entry.beatsaver_upvotes, entry.beatsaver_downvotes = total, up, down
    if not _valid_rating(entry.beatsaver_rating):
        entry.beatsaver_rating = _valid_rating(meta.get("beatsaver_rating"))
    if meta.get("beatsaver_curated"):
        entry.beatsaver_curated = True
    if meta.get("beatsaver_verified_mapper"):
        entry.beatsaver_verified_mapper = True
    if not entry.song_author:
        cached_author = str(meta.get("song_author") or "").strip()
        if cached_author:
            entry.song_author = cached_author
    if not entry.mapper:
        cached_mapper = str(meta.get("mapper") or "").strip()
        if cached_mapper:
            entry.mapper = cached_mapper


def _valid_vote_counts(total, up, down) -> bool:
    return (all(type(n) is int and n >= 0 for n in (total, up, down))
            and total > 0 and up + down == total)


def _beatsaver_votes_known(entry: MapEntry) -> bool:
    return entry.source == "beatsaver" or _valid_vote_counts(
        entry.beatsaver_votes, entry.beatsaver_upvotes, entry.beatsaver_downvotes)


def _beatsaver_sort_value(entry: MapEntry, value: float) -> float:
    """未取得の票数は実際の 0 票より小さく扱う。"""
    return value if _beatsaver_votes_known(entry) and value is not None else -1


def _valid_rating(value) -> float:
    try:
        rating = float(value)
    except (TypeError, ValueError, OverflowError):
        return 0.0
    return rating if 0 < rating <= 100 else 0.0


def _beatsaver_rating_percent(entry: MapEntry) -> float:
    """BeatSaver の Rating を % で返す。BeatSaver の一覧は player_pp に % を持ち、ほかの一覧は取得した metadata を使う。"""
    if entry.source == "beatsaver":
        return _valid_rating(entry.player_pp)
    rating = _valid_rating(entry.beatsaver_rating)
    return rating * 100.0 if rating <= 1.0 else rating


def _enrich_entries_with_beatsaver_cache(entries: List[MapEntry]) -> List[MapEntry]:
    """BeatSaver cache を一括反映して entries を補完する。"""
    if not entries:
        return entries
    cache = load_beatsaver_meta_cache()
    for entry in entries:
        song_hash = (entry.song_hash or "").upper()
        _apply_beatsaver_meta(entry, cache.get(song_hash))
    return entries


def _cache_beatsaver_meta_from_entries(entries: List[MapEntry]) -> List[MapEntry]:
    """entries 由来の BeatSaver metadata を cache へ追記して再反映する。"""
    meta_entries = []
    for entry in entries:
        song_hash = (entry.song_hash or "").upper()
        if not song_hash:
            continue
        if not any(
            (
                entry.beatsaver_key,
                entry.beatsaver_page_url,
                entry.beatsaver_download_url,
                entry.beatsaver_cover_url,
                entry.beatsaver_preview_url,
                entry.beatsaver_description,
            )
        ):
            continue
        meta_entries.append({
            "hash": song_hash,
            **({"beatsaver_bpm": entry.bpm} if entry.source == "beatsaver" else {}),
            **({"beatsaver_charts": {f"{entry.mode}:{entry.difficulty}": {"njs": entry.njs, "nps": entry.nps}}}
               if entry.source == "beatsaver" and entry.memo_chart_known and (entry.njs or entry.nps) else {}),
            "beatsaver_key": str(entry.beatsaver_key or "").strip(),
            "beatsaver_page_url": str(entry.beatsaver_page_url or "").strip(),
            "beatsaver_download_url": str(entry.beatsaver_download_url or "").strip(),
            "beatsaver_cover_url": str(entry.beatsaver_cover_url or "").strip(),
            "beatsaver_preview_url": str(entry.beatsaver_preview_url or "").strip(),
            "beatsaver_description": str(entry.beatsaver_description or ""),
            "beatsaver_uploaded_ts": int(entry.beatsaver_uploaded_ts or 0),
            "beatsaver_rating": float(entry.beatsaver_rating or 0.0),
            "beatsaver_votes": int(entry.beatsaver_votes or 0),
            "beatsaver_upvotes": int(entry.beatsaver_upvotes or 0),
            "beatsaver_downvotes": int(entry.beatsaver_downvotes or 0),
            "song_name": str(entry.song_name or ""),
            "song_author": str(entry.song_author or ""),
            "mapper": str(entry.mapper or ""),
        })
    if meta_entries:
        upsert_beatsaver_meta_cache(meta_entries)
    return _enrich_entries_with_beatsaver_cache(entries)


def _missing_chart_hashes(entries: List[MapEntry], cache: Dict[str, dict]) -> OrderedDict[str, None]:
    """同じ曲の全行を調べ、未取得の難易度がある曲を表示順に返す。"""
    missing = OrderedDict()
    for entry in entries:
        key = (entry.song_hash or "").upper()
        if not key or not (entry.memo_chart_known and entry.mode and entry.difficulty):
            continue
        if _metric(entry.njs) and _metric(entry.nps):
            continue
        if not _lookup_done(_matching_meta(cache, key)):
            missing[key] = None
    return missing


def _needs_beatsaver_duration(entry: MapEntry, meta: Optional[dict]) -> bool:
    """曲長が無く、BeatSaver の曲長もまだ取得していないか。"""
    return entry.duration_seconds <= 0 and "beatsaver_duration" not in (meta or {})


def _collect_beatsaver_cache_targets(entries: List[MapEntry]) -> Tuple[List[str], Dict[str, str]]:
    """BeatSaver API 補完が必要な hash と seed key を収集する。"""
    missing_hashes: List[str] = []
    seed_map: Dict[str, str] = {}
    seen_hashes: set[str] = set()
    cache = load_beatsaver_meta_cache()
    for entry in entries:
        song_hash = (entry.song_hash or "").upper()
        if not song_hash or song_hash in seen_hashes:
            continue
        seen_hashes.add(song_hash)
        if entry.beatsaver_key:
            seed_map[song_hash] = str(entry.beatsaver_key).strip()
        has_link = bool(entry.beatsaver_key or entry.beatsaver_page_url or entry.beatsaver_download_url)
        # beatsaver_curated キーが存在しない旧キャッシュエントリも API 再取得対象に含める
        needs_refresh = "beatsaver_curated" not in (cache.get(song_hash) or {})
        if not has_link or needs_refresh or _needs_beatsaver_duration(entry, cache.get(song_hash)):
            missing_hashes.append(song_hash)
    return missing_hashes, seed_map


def _cache_missing_beatsaver_metadata(
    entries: List[MapEntry],
    on_progress: Optional[Callable[[int, int, str], None]] = None,
) -> List[MapEntry]:
    """不足している BeatSaver metadata を取得して entries を更新する。"""
    missing_hashes, seed_map = _collect_beatsaver_cache_targets(entries)
    if not missing_hashes and not seed_map:
        return _enrich_entries_with_beatsaver_cache(entries)

    def _progress(done: int, total: int) -> None:
        if on_progress is not None:
            on_progress(done, total, f"Updating BeatSaver metadata... {done}/{total}")

    total = len(missing_hashes)
    if total > 0 and on_progress is not None:
        on_progress(0, total, f"Updating BeatSaver metadata... 0/{total}")
    if missing_hashes or seed_map:
        update_beatsaver_meta_cache(missing_hashes, seed_map=seed_map, on_progress=_progress)
    return _enrich_entries_with_beatsaver_cache(entries)


# ──────────────────────────────────────────────────────────────────────────────
# データ読み込み
# ──────────────────────────────────────────────────────────────────────────────

def _snapshot_logic():
    """Snapshot 系処理モジュールを遅延 import して返す。"""
    from .playlist import playlist_snapshot as module

    return module


def _maps_logic():
    """Maps 系処理モジュールを遅延 import して返す。"""
    from .playlist import playlist_maps as module

    return module


def _ss_player_score_info(scores: Dict, lb_id: str, max_score_from_map: int = 0) -> Tuple[float, bool, bool, float, int, str]:
    """Snapshot ロジックの ScoreSaber スコア抽出 helper を委譲呼び出しする。"""
    return _snapshot_logic()._ss_player_score_info(scores, lb_id, max_score_from_map)


def _bl_player_score_info(scores: Dict, map_id: str) -> Tuple[float, bool, bool, float, int, str]:
    """Snapshot ロジックの BeatLeader スコア抽出 helper を委譲呼び出しする。"""
    return _snapshot_logic()._bl_player_score_info(scores, map_id)


def _ss_player_score_timeset(scores: Dict, lb_id: str) -> int:
    """ScoreSaber スコアから日時を引く helper を委譲呼び出しする。"""
    return _snapshot_logic()._ss_player_score_timeset(scores, lb_id)


def _bl_player_score_timeset(scores: Dict, map_id: str) -> int:
    """BeatLeader スコアから日時を引く helper を委譲呼び出しする。"""
    return _snapshot_logic()._bl_player_score_timeset(scores, map_id)


def _file_signature(*paths: Path) -> Tuple[Tuple[str, bool, int, int], ...]:
    """キャッシュ差分判定用のファイル署名を返す。"""
    return _snapshot_logic()._file_signature(*paths)


def _snapshot_data_signature(steam_id: Optional[str]) -> Tuple[Tuple[str, bool, int, int], ...]:
    """playlist_snapshot 側の snapshot_data_signature を呼ぶ互換ラッパー。"""
    return _snapshot_logic().snapshot_data_signature(steam_id)


def _clone_entries(entries: List[MapEntry]) -> List[MapEntry]:
    """MapEntry 配列の複製処理を委譲呼び出しする。"""
    return _snapshot_logic()._clone_entries(entries)


def load_ss_maps(
    steam_id: Optional[str] = None,
    filter_stars: bool = True,
    mode: Optional[str] = None,
) -> List[MapEntry]:
    """ScoreSaber ranked maps 一覧を読み込む（mode 省略時は PPv2 / PPv3 の選択に従う）。"""
    return _snapshot_logic().load_ss_maps(steam_id, filter_stars, mode)


def load_bl_maps(steam_id: Optional[str] = None) -> List[MapEntry]:
    """BeatLeader ranked maps 一覧を読み込む。"""
    return _snapshot_logic().load_bl_maps(steam_id)


def _build_ss_score_hash_index(ss_scores: Dict[str, dict]) -> Dict[Tuple[str, str, str], Tuple[float, bool, bool, float, int, str, int]]:
    """ScoreSaber スコア辞書を hash 索引へ変換する。"""
    return _snapshot_logic()._build_ss_score_hash_index(ss_scores)


def _build_ss_hash_index(entries: List[MapEntry]) -> Dict[Tuple[str, str, str], MapEntry]:
    """ScoreSaber entries を hash 索引へ変換する。"""
    return _snapshot_logic()._build_ss_hash_index(entries)


def _build_bl_hash_index(entries: List[MapEntry]) -> Dict[Tuple[str, str, str], MapEntry]:
    """BeatLeader entries を hash 索引へ変換する。"""
    return _snapshot_logic()._build_bl_hash_index(entries)


def _build_bl_score_hash_index(bl_scores: Dict[str, dict]) -> Dict[Tuple[str, str, str], Tuple[float, bool, bool, float, int, str, int]]:
    """BeatLeader スコア辞書を hash 索引へ変換する。"""
    return _snapshot_logic()._build_bl_score_hash_index(bl_scores)


def _build_bl_replay_hash_index(bl_scores: Dict[str, dict]) -> Dict[Tuple[str, str, str], str]:
    """BeatLeader replay URL を hash 索引へ変換する。"""
    return _snapshot_logic()._build_bl_replay_hash_index(bl_scores)


def _build_bl_leaderboard_hash_index(bl_scores: Dict[str, dict]) -> Dict[Tuple[str, str, str], str]:
    """BeatLeader leaderboard id を hash 索引へ変換する。"""
    return _snapshot_logic()._build_bl_leaderboard_hash_index(bl_scores)


def _load_cached_player_score_dicts(steam_id: Optional[str]) -> Tuple[Dict[str, dict], Dict[str, dict]]:
    """保存済み player score 辞書群を読み込む。"""
    return _snapshot_logic()._load_cached_player_score_dicts(steam_id)


def _refresh_entries_from_cached_player_scores(entries: List[MapEntry], steam_id: Optional[str]) -> set[str]:
    """cached player score を entries に再適用する。"""
    return _snapshot_logic()._refresh_entries_from_cached_player_scores(entries, steam_id)


def _apply_entry_snapshot_service_field(entry: MapEntry, service_entry: MapEntry) -> None:
    """別サービス entry の Snapshot 表示列だけを転写する。"""
    _snapshot_logic()._apply_entry_snapshot_service_field(entry, service_entry)


def _load_snapshot_service_entries_from_cache(steam_id: Optional[str]) -> Dict[str, List[MapEntry]]:
    """Snapshot 用のサービス別 entries を cache から読み込む。"""
    return _snapshot_logic()._load_snapshot_service_entries_from_cache(steam_id)


def _refresh_snapshot_entries_service_columns(
    entries: List[MapEntry],
    steam_id: Optional[str],
    mode: Optional[str] = None,
) -> None:
    """Snapshot entries のサービス列を cache から補完し直す。"""
    _snapshot_logic()._refresh_snapshot_entries_service_columns(entries, steam_id, mode)


def _fetch_bl_leaderboards_by_hash(session: requests.Session, song_hash: str) -> Dict[Tuple[str, str], str]:
    """BeatLeader API から hash 対応 leaderboard id 一覧を取得する。"""
    return _maps_logic()._fetch_bl_leaderboards_by_hash(session, song_hash)


def _fetch_bl_top_replay_url(session: requests.Session, leaderboard_id: str, countries: str = "") -> str:
    """BeatLeader API から top replay URL を取得する。"""
    return _maps_logic()._fetch_bl_top_replay_url(session, leaderboard_id, countries)


def _normalize_duration_seconds(value: object) -> int:
    """長さ表現を int 秒へ正規化する。"""
    return _maps_logic()._normalize_duration_seconds(value)


def load_bplist_maps(
    bplist_path: Path,
    service: str,
    steam_id: Optional[str] = None,
    on_progress: Optional[Callable[[int, int, str], None]] = None,
    ss_mode: Optional[str] = None,
) -> List[MapEntry]:
    """.bplist / .json を MapEntry 一覧として読み込む。"""
    return _maps_logic().load_bplist_maps(bplist_path, service, steam_id, on_progress=on_progress, ss_mode=ss_mode)


def load_beatsaver_maps(
    steam_id: Optional[str] = None,
    query: str = "",
    days: int = 7,
    min_rating: float = 0.0,
    min_votes: int = 0,
    max_maps: Optional[int] = None,
    from_dt: Optional[datetime] = None,
    to_dt: Optional[datetime] = None,
    unranked_only: bool = True,
    exclude_ai: bool = True,
    on_progress: Optional[Callable[[int, int, str], None]] = None,
    on_batch: Optional[Callable[[List[MapEntry]], None]] = None,
    session: Optional[requests.Session] = None,
) -> List[MapEntry]:
    """BeatSaver 検索条件から Maps タブ向けの一覧を取得する。"""
    return _maps_logic().load_beatsaver_maps(
        steam_id=steam_id,
        query=query,
        days=days,
        min_rating=min_rating,
        min_votes=min_votes,
        max_maps=max_maps,
        from_dt=from_dt,
        to_dt=to_dt,
        unranked_only=unranked_only,
        exclude_ai=exclude_ai,
        on_progress=on_progress,
        on_batch=on_batch,
        session=session,
    )


# ──────────────────────────────────────────────────────────────────────────────
# 数値ソート対応アイテム
# ──────────────────────────────────────────────────────────────────────────────

# 1 つの一覧で数十万回使うため、値の組み合わせは 1 回だけ作る
_ALIGN_LEFT = Qt.AlignmentFlag.AlignLeft | Qt.AlignmentFlag.AlignVCenter
_ALIGN_RIGHT = Qt.AlignmentFlag.AlignRight | Qt.AlignmentFlag.AlignVCenter


class _StarDeltaItem(QTableWidgetItem):
    """★の増減のセル。値の無い行は、昇順・降順のどちらでも下に並べる。同じ値は曲名の順。"""

    def __init__(self, delta: Optional[float], name: str) -> None:
        text = MISSING if delta is None else f"{delta:+.2f}" if delta else "0.00"
        super().__init__(text)
        self.setTextAlignment(Qt.AlignmentFlag.AlignRight | Qt.AlignmentFlag.AlignVCenter)
        self.delta = delta
        self._name = name.lower()

    def __lt__(self, other: "QTableWidgetItem") -> bool:  # type: ignore[override]
        if not isinstance(other, _StarDeltaItem):
            return False
        table = self.tableWidget()
        descending = table is not None and (
            table.horizontalHeader().sortIndicatorOrder() == Qt.SortOrder.DescendingOrder)
        if self.delta is None and other.delta is None:
            # Qt の降順は比較が反転するので、曲名の順を保つように反転しておく
            return self._name > other._name if descending else self._name < other._name
        if self.delta is None:
            return descending
        if other.delta is None:
            return not descending
        return (self.delta, self._name) < (other.delta, other._name)


class _NumItem(QTableWidgetItem):
    def __init__(self, text: str, sort_val: float = 0.0) -> None:
        """表示文字列とは別に数値ソート値を保持するセル項目。"""
        super().__init__(text)
        self._v = sort_val

    def __lt__(self, other: "QTableWidgetItem") -> bool:  # type: ignore[override]
        """保持している数値を使って並び順比較を行う。"""
        other_v = other._v if isinstance(other, _NumItem) else 0.0  # type: ignore[attr-defined]
        return self._v < other_v


# 難易度アイコン: Beat Saber 公式カラー + 短縮テキスト
_DIFF_INFO: Dict[str, tuple] = {
    "Easy":       ("Es",  QColor("#1acc1a")),
    "Normal":     ("N",  QColor("#59b0f4")),
    "Hard":       ("H",  QColor("#f4a015")),
    "Expert":     ("Ex",   QColor("#ff4e4e")),
    "ExpertPlus": ("E+",  QColor("#bf2aff")),
}

# モードアイコン
_MODE_INFO: Dict[str, str] = {
    "Standard":  "2S",
    "OneSaber":  "1S",
    "NoArrows":  "NA",
    "90Degree":  "90°",
    "360Degree": "360°",
    "Lightshow": "LS",
    "Lawless":   "Law",
}

def _beatsaver_song_marker_color(entry: MapEntry) -> Optional[QColor]:
    """BeatSaver のキュレート済みマップ（紫）または Verified Mapper（緑）の帯色を返す。"""
    if entry.beatsaver_curated:
        return QColor("#8E44ED") if not is_dark() else QColor("#B07CFF")
    if entry.beatsaver_verified_mapper:
        return QColor("#4CAF50") if not is_dark() else QColor("#7BE07F")
    return None


def _diff_item(difficulty: str) -> QTableWidgetItem:
    """難易度短縮表記と色付き背景を持つセル項目を返す。"""
    short, color = _DIFF_INFO.get(difficulty, (difficulty[:4], QColor("#aaaaaa")))
    _diff_val = {"Easy": 1, "Normal": 3, "Hard": 5, "Expert": 7, "ExpertPlus": 9}
    item = _NumItem(short or MISSING, float(_diff_val.get(difficulty, 0)))
    item.setBackground(color)
    item.setForeground(QColor("#DDDDDD") if is_dark() else QColor("#000000"))
    item.setToolTip(difficulty)
    item.setTextAlignment(Qt.AlignmentFlag.AlignCenter)
    # 太字にする（ただし、環境によってはフォントサイズが変わってしまうため、スタイルシートで擬似的に太字にする）
    font = item.font()
    font.setBold(True)
    item.setFont(font)
    return item


def _mode_item(mode: str) -> QTableWidgetItem:
    """プレイモード短縮表記のセル項目を返す。"""
    short = _MODE_INFO.get(mode, mode[:4])
    item = _NumItem(short or MISSING, float(_MODE_ORDER.get(mode, 0)))
    item.setToolTip(mode)
    item.setTextAlignment(Qt.AlignmentFlag.AlignCenter)
    return item


def _format_duration(seconds: int) -> str:
    """秒数を一覧表示用の hh:mm:ss / mm:ss 文字列へ変換する。"""
    if seconds <= 0:
        return MISSING
    minutes, sec = divmod(seconds, 60)
    hours, minutes = divmod(minutes, 60)
    if hours > 0:
        return f"{hours}:{minutes:02d}:{sec:02d}"
    return f"{minutes}:{sec:02d}"


def _duration_item(seconds: int) -> QTableWidgetItem:
    """曲長セル用の数値ソート付き項目を返す。"""
    item = _NumItem(_format_duration(seconds), float(seconds))
    item.setTextAlignment(_ALIGN_RIGHT)
    return item


def _preview_text_to_html(text: str) -> str:
    """プレビューテキストを簡易 HTML へ変換し URL/Markdown リンクを有効化する。"""
    if not text:
        return ""

    escaped = html.escape(text)
    escaped = re.sub(
        r'\[([^\]]+)\]\((https?://[^\s)]+)\)',
        lambda match: f'<a href="{match.group(2)}">{match.group(1)}</a>',
        escaped,
    )
    escaped = re.sub(
        r'(?<!["=])(https?://[^\s<]+)',
        lambda match: f'<a href="{match.group(1)}">{match.group(1)}</a>',
        escaped,
    )
    return escaped.replace("\n", "<br>")


def _format_played_at(ts: int) -> str:
    """プレイ日時 Unix 秒を一覧表示文字列へ変換する。"""
    if ts <= 0:
        return MISSING
    return datetime.fromtimestamp(ts).isoformat(" ", "minutes")


def _played_at_item(ts: int) -> QTableWidgetItem:
    """プレイ日時列用の数値ソート付きセル項目を返す。"""
    item = _NumItem(_format_played_at(ts), float(ts))
    item.setTextAlignment(_ALIGN_RIGHT)
    return item


def _bl_maps_played_sort_value(entry: "MapEntry") -> float:
    """Maps タブの BL Played 列の並べ替えの値（_played_status_item と同じ）。"""
    ts = _bl_effective_played_at_ts(entry)
    if ts > 0:
        return float(ts)
    return 0.0 if _bl_has_played_score(entry) else -1.0


def _played_status_item(ts: int, played: bool) -> QTableWidgetItem:
    """日時がない場合は Played / - を含めて状態表示するセル項目を返す。"""
    if ts > 0:
        return _played_at_item(ts)
    item = _NumItem("Played" if played else MISSING, 0.0 if played else -1.0)
    item.setTextAlignment(_ALIGN_RIGHT)
    return item


def _format_source_date(ts: int, *, include_time: bool = False) -> str:
    """譜面の作成日・ランク日を表示用文字列へ変換する。"""
    if ts <= 0:
        return MISSING
    fmt = "%Y-%m-%d %H:%M" if include_time else "%Y-%m-%d"
    return datetime.fromtimestamp(ts).strftime(fmt)


def _source_date_item(ts: int, *, include_time: bool = False) -> QTableWidgetItem:
    """Source Date 列用の数値ソート付きセル項目を返す。"""
    sort_value = float(ts) if ts > 0 else -1.0
    item = _NumItem(_format_source_date(ts, include_time=include_time), sort_value)
    item.setTextAlignment(_ALIGN_LEFT)
    return item


def _sort_dir_from_mode(sort_mode: str) -> str:
    """sort_mode 文字列から 'asc'/'desc' を返す。"""
    return "desc" if sort_mode in (
        "ss_pp_high", "ss_acc_high", "ss_rank_high", "ss_star_desc", "ss_played_desc",
        "bl_pp_high", "bl_acc_high", "bl_rank_high", "bl_star_desc", "bl_played_desc",
        "acc_ap_high", "accsvc_acc_high", "acc_rank_high", "acc_complexity_desc", "acc_cat_desc", "acc_played_desc",
        "rl_ap_high", "rl_acc_high", "rl_rank_high", "rl_complexity_desc", "rl_cat_desc", "rl_played_desc",
        "pp_high", "ap_high", "acc_high", "rank_high", "star_desc", "fc_desc", "duration_desc",
        "bs_rate_high", "bs_upvotes_high", "bs_downvotes_high", "reweight_desc",
        "bl_watched_desc", "bl_mapper_played_desc",
        "bl_maps_watched_desc", "bl_maps_played_desc",
        "status_desc", "song_desc", "date_desc", "playtime_desc", "diff_desc", "mode_desc", "cat_desc",
        "mapper_desc", "author_desc", "memo_desc",
        "njs_desc", "nps_desc", "bpm_desc",
        "ss_fc_desc", "bl_fc_desc", "rl_fc_desc", "ss_miss_desc", "bl_miss_desc", "rl_miss_desc", "mods_desc", "dl_desc", "del_desc",
    ) else "asc"


def _make_playlist_cover(
    cover_type: str,  # "star" | "true" | "standard" | "tech" | "default"
    label: str = "",  # "star" 時は星数文字列
    sort_dir: str = "asc",  # "asc" | "desc"
    source: str = "",  # "ss" | "bl" | "rl" | ""
) -> str:
    """プレイリストカバー画像を生成し data:image/png;base64,... を返す。

    cover_type:
        "star"     → SS: scoresaber_logo.svg / BL: beatleader_logo.webp + ★N (黄)
        "true"     → asssaber_logo + Tr (緑)
        "standard" → asssaber_logo + St (青)
        "tech"     → asssaber_logo + Tc (赤)
        "default"  → SS/BL ロゴ or app_icon のみ
    sort_dir: "asc" → ⇧, "desc" → ⇩
    """
    SIZE = 256

    # ベース画像選択
    if cover_type in ("true", "standard", "tech"):
        base_path = RESOURCES_DIR / "asssaber_logo.webp"
    elif source == "ss":
        base_path = RESOURCES_DIR / "scoresaber_logo.svg"
    elif source == "bl":
        base_path = RESOURCES_DIR / "beatleader_logo.webp"
    elif source == "acc":
        base_path = RESOURCES_DIR / "asssaber_logo.webp"
    elif source == "rl":
        base_path = RESOURCES_DIR / "asssaber_logo.webp"
    else:
        base_path = RESOURCES_DIR / "app_icon.png"

    if str(base_path).endswith(".svg") and base_path.exists():
        renderer = QSvgRenderer(str(base_path))
        base_img = QImage(SIZE, SIZE, QImage.Format.Format_ARGB32)
        base_img.fill(QColor(30, 30, 30))
        _svg_painter = QPainter(base_img)
        renderer.render(_svg_painter)
        _svg_painter.end()
    elif base_path.exists():
        base_img = QImage(str(base_path))
        base_img = base_img.scaled(
            SIZE, SIZE,
            Qt.AspectRatioMode.KeepAspectRatioByExpanding,
            Qt.TransformationMode.SmoothTransformation,
        )
        cx = (base_img.width() - SIZE) // 2
        cy = (base_img.height() - SIZE) // 2
        base_img = base_img.copy(cx, cy, SIZE, SIZE)
    else:
        base_img = QImage(SIZE, SIZE, QImage.Format.Format_ARGB32)
        base_img.fill(QColor(30, 30, 30))

    canvas = base_img.convertToFormat(QImage.Format.Format_ARGB32)
    painter = QPainter(canvas)
    painter.setRenderHint(QPainter.RenderHint.Antialiasing)
    painter.setRenderHint(QPainter.RenderHint.TextAntialiasing)

    # カテゴリ・ラベル設定
    if cover_type == "true":
        main_text, text_color = "True", QColor(0, 220, 80)
    elif cover_type == "standard":
        main_text, text_color = "Std", QColor(80, 180, 255)
    elif cover_type == "tech":
        main_text, text_color = "Tech", QColor(255, 80, 80)
    elif cover_type == "star":
        main_text, text_color = f"\u2605{label}", QColor(255, 220, 0)
    else:
        main_text, text_color = "", QColor(255, 255, 255)

    arrow = "\u21e7" if sort_dir == "asc" else "\u21e9"

    if main_text:
        from PySide6.QtCore import QRect as _QRect
        from PySide6.QtGui import QFontMetrics as _QFM
        bar_h = SIZE // 2  # 128px — テキストが確実に入る高さ
        painter.fillRect(0, SIZE - bar_h, SIZE, bar_h, QColor(0, 0, 0, 190))
        # フォントサイズをテキストが収まるよう自動調整（ピクセル単位）
        text_area = _QRect(8, SIZE - bar_h + 8, SIZE - 16, bar_h - 16)
        px = 72  # 開始ピクセルサイズ
        font_main = QFont("Segoe UI", 1, QFont.Weight.Black)
        font_main.setPixelSize(px)
        while px > 8:
            fm = _QFM(font_main)
            br = fm.boundingRect(main_text)
            if br.width() <= text_area.width() and br.height() <= text_area.height():
                break
            px -= 2
            font_main.setPixelSize(px)
        painter.setFont(font_main)
        # 影
        painter.setPen(QColor(0, 0, 0, 230))
        painter.drawText(_QRect(text_area.x() + 2, text_area.y() + 2,
                                text_area.width(), text_area.height()),
                         Qt.AlignmentFlag.AlignCenter, main_text)
        # 本体
        painter.setPen(text_color)
        painter.drawText(text_area, Qt.AlignmentFlag.AlignCenter, main_text)

    # ソート矢印（右下隅）
    from PySide6.QtCore import QRect as _QRect2
    font_arrow = QFont("Segoe UI Symbol", 1, QFont.Weight.Bold)
    font_arrow.setPixelSize(28)
    painter.setFont(font_arrow)
    painter.setPen(QColor(0, 0, 0, 200))
    painter.drawText(_QRect2(SIZE - 50, SIZE - 40, 48, 38),
                     Qt.AlignmentFlag.AlignRight | Qt.AlignmentFlag.AlignBottom, arrow)
    painter.setPen(QColor(255, 255, 255, 230))
    painter.drawText(_QRect2(SIZE - 52, SIZE - 42, 48, 38),
                     Qt.AlignmentFlag.AlignRight | Qt.AlignmentFlag.AlignBottom, arrow)

    painter.end()

    fd, tmp_path = tempfile.mkstemp(suffix=".png")
    os.close(fd)
    try:
        canvas.save(tmp_path)
        with open(tmp_path, "rb") as f:
            png_data = f.read()
    finally:
        os.unlink(tmp_path)
    return "data:image/png;base64," + base64.b64encode(png_data).decode("ascii")


def _make_bplist(title: str, entries: List[MapEntry], image: str = "") -> dict:
    """MapEntry の並びから bplist を作る。

    - 1 行を 1 項目（難易度 1 つ）にし、渡された順に並べる。同じ曲（hash）の行もまとめない。
    - 難易度が分からない行は、難易度を付けずに曲全体として出す。
      以前は ExpertPlus を補っていたので、E+ の無い譜面だと壊れたエントリになっていた。
    - hash が無く BeatSaver の key だけ分かる曲は key で出す。どちらも無ければ出さない。
    """
    songs: List[dict] = []
    for e in entries:
        song_hash = (e.song_hash or "").strip().upper()
        key = str(getattr(e, "beatsaver_key", "") or "").strip()
        if not song_hash and not key:
            continue
        song: dict = {"songName": e.song_name}
        if e.difficulty:
            song["difficulties"] = [{"characteristic": e.mode or "Standard", "name": e.difficulty}]
        if song_hash:
            song["hash"] = song_hash
        else:
            song["key"] = key
        songs.append(song)
    return {
        "playlistTitle": title,
        "playlistAuthor": "MyBeatSaberStats",
        "image": image,
        "songs": songs,
    }


def _save_bplist(parent: QWidget, title: str, entries: List[MapEntry], init_dir: str = "", image: str = "") -> Optional[str]:
    """bplist ファイルを保存ダイアログで保存する。保存したファイルのパスを返す（キャンセル時は None）。"""
    if not entries:
        QMessageBox.information(parent, ui_text("Export", "出力"), ui_text("No maps to export.", "出力するマップがありません。"))
        return None

    safe_title = title.replace(" ", "_").replace("/", "-")
    default_name = str(Path(init_dir) / f"{safe_title}.bplist") if init_dir else f"{safe_title}.bplist"
    path, _ = QFileDialog.getSaveFileName(
        parent, ui_text("Save bplist file", "bplist ファイルを保存"), default_name,
        "BeatSaber Playlist (*.bplist);;JSON (*.json)"
    )
    if not path:
        return None

    bplist = _make_bplist(title, entries, image)
    try:
        Path(path).write_text(json.dumps(bplist, ensure_ascii=False, indent=2), encoding="utf-8")
        return path
    except Exception as e:
        QMessageBox.critical(parent, ui_text("Save Error", "保存エラー"), str(e))
        return None


def _fetch_rl_ap_index(
    player_id: str,
    session: Optional[requests.Session] = None,
) -> Dict[str, Tuple[float, int, int, float, dict]]:
    """AccSaber Reloaded プレイヤーの mapDifficultyId → (ap, rank, played_at_ts, accuracy, stats) インデックスを取得する。

    キャッシュが存在する場合はキャッシュから読み込む。
    """
    if not player_id:
        return {}

    def _build_index(scores: list) -> Dict[str, Tuple[float, int, int, float, dict]]:
        result: Dict[str, Tuple[float, int, int, float, dict]] = {}
        for score in scores:
            diff_id = score.get("mapDifficultyId")
            ap = float(score.get("ap") or 0)
            rank = int(score.get("rank") or 0)
            played_at_ts = _parse_iso_datetime_to_ts(score.get("timeSet"))
            if diff_id and ap > 0:
                prev_ap = result.get(diff_id, (0.0, 0, 0, 0.0))[0]
                if prev_ap < ap:
                    miss, bad = score.get("misses"), score.get("badCuts")
                    stats = {"fc": score.get("fullCombo"), "mods": accsaber_mods(score.get("modifierIds")),
                             "misses": miss + bad if miss is not None and bad is not None else None}
                    result[diff_id] = (ap, rank, played_at_ts, float(score.get("accuracy") or 0) * 100, stats)
        return result

    from .accsaber_reloaded import load_player_scores_from_cache as _load_rl_score_cache
    _cached = _load_rl_score_cache(player_id)
    if _cached is not None:
        return _build_index(_cached)

    if session is None:
        session = make_session()
    from .accsaber_reloaded import BASE_URL as _RL_BASE, _PAGE_SIZE as _RL_PAGE
    all_scores: list = []
    page = 0
    while True:
        resp = session.get(
            f"{_RL_BASE}/users/{player_id}/scores",
            params={"page": page, "size": _RL_PAGE},
            timeout=30,
        )
        resp.raise_for_status()
        data = resp.json()
        all_scores.extend(data.get("content", []))
        if data.get("last", True):
            break
        page += 1
    return _build_index(all_scores)


def load_accsaber_reloaded_maps(
    steam_id: Optional[str] = None,
    category: str = "all",
    on_progress=None,
    check_new_batches: bool = True,
) -> List[MapEntry]:
    """AccSaber Reloaded のマップ一覧を構築し、API 別リクエスト数をログへ出す。

    check_new_batches=False（画面の表示）では、保存済みの全マップをそのまま使用し、通信しない。
    保存済みの全マップは Snapshot の取得と update_all_maps_cache_if_stale() が更新する。
    """
    from .http_client import request_scope

    with request_scope(f"AccSaber マップ取得 category={category}"):
        return _load_accsaber_reloaded_maps(steam_id, category, on_progress, check_new_batches)


def _load_accsaber_reloaded_maps(
    steam_id: Optional[str] = None,
    category: str = "all",
    on_progress=None,
    check_new_batches: bool = True,
) -> List[MapEntry]:
    """AccSaber Reloaded の全マップ（保存済みが無ければ API から取得）に BL ランク情報を付与する。

    category: "all" | "true" | "standard" | "tech"
    on_progress(done: int, total: int, label: str) — 進捗コールバック（省略可）
    """
    from .accsaber_reloaded import CATEGORY_IDS, is_active_difficulty

    _RL_DIFF_TO_BS: Dict[str, str] = {
        "EASY":        "Easy",
        "NORMAL":      "Normal",
        "HARD":        "Hard",
        "EXPERT":      "Expert",
        "EXPERT_PLUS": "ExpertPlus",
    }
    _NON_OVERALL_IDS = {k: v for k, v in CATEGORY_IDS.items() if k != "overall"}
    _UUID_TO_CAT: Dict[str, str] = {v: k for k, v in _NON_OVERALL_IDS.items()}  # uuid → "true"/"standard"/"tech"
    target_cat_uuids: set
    if category == "all":
        target_cat_uuids = set(_NON_OVERALL_IDS.values())
    else:
        uuid = _NON_OVERALL_IDS.get(category, "")
        target_cat_uuids = {uuid} if uuid else set()

    # 元のファイルがどれも更新されていなければ、前に作った一覧を使用する
    def _sources() -> Tuple[Tuple[str, bool, int, int], ...]:
        names = ["accsaber_reloaded_maps.json", "beatleader_ranked_maps.json"]
        if steam_id:
            names += [f"accsaber_reloaded_player_scores_{steam_id}.json",
                      f"beatleader_player_scores_{steam_id}.json", f"scoresaber_player_scores_{steam_id}.json"]
        return _file_signature(*(_CACHE_DIR / name for name in names))

    logic = _snapshot_logic()
    sources = _sources()
    cache_key = ("acc", steam_id or "", category, sources)
    if not check_new_batches:
        cached_entries = logic._MAP_ENTRIES_CACHE.get(cache_key)
        if cached_entries is not None:
            if on_progress:
                on_progress(1, 1, "Done")
            return _enrich_entries_with_beatsaver_cache(_clone_entries(cached_entries))
    # スコアが保存されていないプレイヤーの AP は API から取得するため、更新されたかをファイルでは判定できない
    reusable = not steam_id or sources[2][1]

    # AccSaber Reloaded の全マップを取得（キャッシュ優先）
    session = make_session()

    def _rl_progress(page: int, total: int) -> None:
        if on_progress:
            on_progress(page, total, f"Fetching AccSaber maps... {page}/{total}")

    from .accsaber_reloaded import (
        fetch_and_store_all_maps,
        load_all_maps_from_cache,
        load_all_maps_with_recent_batch_fallback as _load_rl_cache,
    )
    all_maps = _load_rl_cache(session=session) if check_new_batches else load_all_maps_from_cache()
    if all_maps is None:
        all_maps = fetch_and_store_all_maps(session, on_progress=_rl_progress)
    elif on_progress:
        on_progress(1, 1, "Loaded AccSaber maps from cache")

    # RL プレイヤースコア (AP, rank) を mapDifficultyId でインデックス化
    rl_ap_index: Dict[str, Tuple[float, int, int, float, dict]] = {}
    if steam_id:
        if on_progress:
            on_progress(0, 1, "Fetching RL player scores (AP)...")
        try:
            rl_ap_index = _fetch_rl_ap_index(steam_id, session=session)
        except Exception:
            reusable = False  # AP 取得失敗時は 0 のまま（次の表示で取得し直す）
        if on_progress:
            on_progress(1, 1, "Done")

    # BL プレイヤースコアと、SS プレイヤースコア（BL スコアが無い場合のフォールバック）を読み込む
    bl_scores: Dict[str, dict] = {}
    ss_scores: Dict[str, dict] = {}
    if steam_id:
        bl_scores = score_files.load_scores(_CACHE_DIR / f"beatleader_player_scores_{steam_id}.json", "bl_scores")
        ss_scores = score_files.load_scores(_CACHE_DIR / f"scoresaber_player_scores_{steam_id}.json", "ss_scores")

    # BL ランクマップキャッシュを hash インデックス化（スター取得用）
    bl_ranked = load_bl_maps()
    bl_index = _build_bl_hash_index(bl_ranked)

    seen: set = set()
    entries: List[MapEntry] = []

    for song in all_maps:
        s_hash = (song.get("songHash") or "").upper()
        s_name = song.get("songName") or ""
        s_author = song.get("songAuthorName") or ""

        for diff in song.get("difficulties") or []:
            if not is_active_difficulty(diff):
                continue
            cat_uuid = diff.get("categoryId", "")
            if cat_uuid not in target_cat_uuids:
                continue
            acc_cat = _UUID_TO_CAT.get(cat_uuid, "")

            char = diff.get("characteristic") or "Standard"
            diff_bs = _RL_DIFF_TO_BS.get(diff.get("difficulty", ""), "ExpertPlus")
            key = (s_hash, char, diff_bs)
            if key in seen:
                continue
            seen.add(key)

            # BL leaderboard ID でプレイヤースコアを取得
            bl_lb_id = str(diff.get("blLeaderboardId") or "")
            complexity = float(diff.get("complexity") or 0.0)
            bl_pp, bl_cleared, bl_nf, bl_acc, bl_rank_val, bl_mods = _bl_player_score_info(bl_scores, bl_lb_id)
            bl_played_at_ts = _bl_player_score_timeset(bl_scores, bl_lb_id)
            bl_has_any_score = bl_pp > 0 or bl_cleared or bl_nf

            # SS スコアも常に取得する
            # AccSaber Reloaded は BL/SS の精度を比較して高い方を採用するだけで
            # モディファイアによる無効化は行わない
            ss_lb_id = str(diff.get("ssLeaderboardId") or "")
            ss_pp_v = 0.0
            ss_cleared = ss_nf = False
            ss_acc_v = 0.0
            ss_rank_v = 0
            ss_mods_v = ""
            ss_played_at_ts = 0
            if ss_lb_id and ss_scores:
                ss_max_score = int(
                    (ss_scores.get(str(ss_lb_id), {}).get("leaderboard") or {}).get("maxScore") or 0
                )
                ss_pp_v, ss_cleared, ss_nf, ss_acc_v, ss_rank_v, ss_mods_v = _ss_player_score_info(
                    ss_scores, ss_lb_id, ss_max_score
                )
                ss_played_at_ts = _ss_player_score_timeset(ss_scores, ss_lb_id)

            # (cleared=2 > nf=1 > unplayed=0, acc) のタプル比較で高い方を採用
            use_ss = (
                (2 if ss_cleared else 1 if ss_nf else 0, ss_acc_v) >
                (2 if bl_cleared else 1 if bl_nf else 0, bl_acc)
            )
            if use_ss:
                cleared, nf_clear, acc, rank, score_mods, player_pp = (
                    ss_cleared, ss_nf, ss_acc_v, ss_rank_v, ss_mods_v, ss_pp_v
                )
                score_src = "SS"
                played_at_ts = ss_played_at_ts
            else:
                cleared, nf_clear, acc, rank, score_mods, player_pp = (
                    bl_cleared, bl_nf, bl_acc, bl_rank_val, bl_mods, bl_pp
                )
                score_src = "BL" if bl_has_any_score else ""
                played_at_ts = bl_played_at_ts if bl_has_any_score else 0

            # RL AP・rank（mapDifficultyId による精定値）
            rl_diff_id = diff.get("id") or ""
            rl_score = rl_ap_index.get(rl_diff_id, (0.0, 0, 0, 0.0))
            ap = rl_score[0]
            rl_rank = rl_score[1]
            rl_played_at_ts = rl_score[2]
            ranked_date_ts = _parse_iso_datetime_to_ts(diff.get("rankedAt") or diff.get("createdAt") or song.get("createdAt"))
            pending = _is_rl_pending_difficulty(diff)

            # BL ランクマップからスター取得 (hash+char+diff 一致)
            bl_entry = bl_index.get(key)
            stars = bl_entry.stars if bl_entry else 0.0

            entries.append(MapEntry(
                song_name=s_name,
                song_author=s_author,
                mapper="",
                song_hash=s_hash,
                difficulty=diff_bs,
                mode=char,
                stars=stars,
                max_pp=0.0,
                player_pp=player_pp,
                cleared=cleared,
                nf_clear=nf_clear,
                player_acc=acc,
                player_rank=rl_rank if rl_rank else rank,
                leaderboard_id=bl_lb_id,
                source="accsaber_reloaded",
                memo_chart_known=bool(diff.get("characteristic") and diff.get("difficulty") in _RL_DIFF_TO_BS),
                bpm=_metric((diff.get("metadata") or {}).get("bpm")),
                nps=_metric(diff.get("nps")),
                njs=_metric(diff.get("njs")),
                acc_category=acc_cat,
                acc_rl_ap=ap,
                rl_stats=rl_score[4] if len(rl_score) > 4 else None,
                rl_player_acc=rl_score[3],
                rl_player_rank_value=rl_rank,
                rl_played_at_ts=rl_played_at_ts,
                acc_complexity=complexity,
                player_mods=score_mods,
                score_source=score_src,
                # BL の未ランク譜面は、AccSaber の譜面情報の曲長を使用する
                duration_seconds=(bl_entry.duration_seconds if bl_entry else 0)
                or _normalize_duration_seconds((diff.get("metadata") or {}).get("duration")),
                played_at_ts=rl_played_at_ts if rl_played_at_ts else played_at_ts,
                source_date_ts=ranked_date_ts,
                pending=pending,
                beatsaver_key=str(song.get("beatsaverCode") or ""),
            ))

    # 作っている間に元のファイルが更新された場合は、次の表示で作り直す
    if reusable and sources[0][1] and _sources() == sources:
        logic._remember_entries(cache_key, entries)
    if on_progress:
        on_progress(1, 1, "Done")
    return _enrich_entries_with_beatsaver_cache(entries)


# ──────────────────────────────────────────────────────────────────────────────
# スレッド通信用シグナル
# ──────────────────────────────────────────────────────────────────────────────

class _LoadSignals(QObject):
    finished = Signal(list)        # List[MapEntry]
    error = Signal(str)            # エラーメッセージ
    progress = Signal(int, int, str)  # done, total, label
    batch = Signal(int, list)      # 段階表示用: (generation, 1 ページ分の List[MapEntry])
    from_worker = Signal(int, str, tuple)  # 読み込みスレッドからの通知: (generation, 上の名前, 引数)


class _WorkerSignal:
    """読み込みスレッドに渡す emit。どの読み込みの通知かを付けて送る。"""

    def __init__(self, signals: _LoadSignals, generation: int, name: str) -> None:
        self._signals, self._generation, self._name = signals, generation, name

    def emit(self, *args) -> None:
        self._signals.from_worker.emit(self._generation, self._name, args)


class _WorkerSignals:
    """1 回の読み込みの通知口。中止した読み込みの遅れた通知を、次の読み込みの結果と区別するためのもの。"""

    def __init__(self, signals: _LoadSignals, generation: int) -> None:
        self.finished = _WorkerSignal(signals, generation, "finished")
        self.error = _WorkerSignal(signals, generation, "error")
        self.progress = _WorkerSignal(signals, generation, "progress")
        self.batch = _WorkerSignal(signals, generation, "batch")


class _SnapshotRefreshSignals(QObject):
    # サービス列を埋めた結果を返す: (generation, refreshed List[MapEntry])
    done = Signal(int, list)
    failed = Signal(int, str)  # (generation, エラーメッセージ)
    accsaber_updated = Signal()  # 保存済みの AccSaber の全マップが更新された


class _RenderJob:
    """1 つの表の分割描画。前から順に描く行（next_row 以降）と、描いた後で描き直す行（refill）を持つ。"""

    def __init__(self, entries: List[MapEntry], next_row: int, populate: Callable[[int, MapEntry], None]) -> None:
        self.entries = entries
        self.next_row = next_row
        self.populate = populate
        self.started = False
        self.refill: List[int] = []
        self.details_only = False
        self.full_ids: set[int] = set()  # サービス列以外も変わった entry


class _ToggleSwitch(QCheckBox):
    """スイッチの形で描くチェックボックス。"""

    _TRACK = QSize(28, 14)

    def sizeHint(self) -> QSize:  # type: ignore[override]
        fm = self.fontMetrics()
        return QSize(self._TRACK.width() + 5 + fm.horizontalAdvance(self.text()) + 2, max(fm.height(), 16))

    def minimumSizeHint(self) -> QSize:  # type: ignore[override]
        return self.sizeHint()

    def hitButton(self, pos) -> bool:  # type: ignore[override]
        return self.rect().contains(pos)

    def paintEvent(self, _event) -> None:  # type: ignore[override]
        on = self.isChecked()
        track = QRectF(0.5, (self.height() - self._TRACK.height()) / 2 + 0.5,
                       self._TRACK.width() - 1, self._TRACK.height() - 1)
        painter = QPainter(self)
        painter.setRenderHint(QPainter.RenderHint.Antialiasing)
        text_color = self.palette().color(QPalette.ColorRole.WindowText)
        fill = QColor("#1976d2")
        off_color = QColor("#9a9a9a" if is_dark() else "#707070")
        # キー操作の位置が分かるよう、フォーカス中は枠を文字色にする
        painter.setPen(QPen(text_color if self.hasFocus() else (fill if on else off_color), 1))
        painter.setBrush(fill if on else Qt.BrushStyle.NoBrush)
        painter.drawRoundedRect(track, track.height() / 2, track.height() / 2)
        painter.setPen(Qt.PenStyle.NoPen)
        painter.setBrush(QColor("#ffffff") if on else off_color)
        radius = track.height() / 2
        painter.drawEllipse(QPointF(track.right() - radius if on else track.left() + radius, track.center().y()), 4, 4)
        painter.setPen(text_color)
        painter.drawText(
            self.rect().adjusted(self._TRACK.width() + 5, 0, 0, 0),
            Qt.AlignmentFlag.AlignVCenter | Qt.AlignmentFlag.AlignLeft,
            self.text(),
        )
        painter.end()


class _PreviewSignals(QObject):
    loaded = Signal(int, str, bytes)
    error = Signal(int, str)
    replay_links_resolved = Signal(int, str, str, str)


class _ThumbnailSignals(QObject):
    loaded = Signal(str, bytes)
    error = Signal(str, str)


class _BeatSaverMetaSignals(QObject):
    finished = Signal(list)
    error = Signal(str)


class _BLMapperStatsSignals(QObject):
    finished = Signal(object, str)
    error = Signal(str)
    progress = Signal(int, int, str)


# ──────────────────────────────────────────────────────────────────────────────
# バッチエクスポート
# ──────────────────────────────────────────────────────────────────────────────

_BATCH_SRC_PREFIX: Dict[str, str] = {
    "ss": "SS", "bl": "BL", "acc": "AS", "rl": "RL", "bs": "BS", "pl": "PL",
}

@dataclass
class _BatchPreset:
    """一括出力プリセットの定義。"""
    label: str
    source: str         # "ss" | "bl" | "rl"
    rl_cat: str         # "true" | "standard" | "tech" | ""
    uncleared: bool     # True = 未クリアのみ
    sort_mode: str      # "star_asc" | "pp_high" | "ap_high"
    filename_base: str  # 出力ファイル名プレフィックス
    split_by_star: bool # True = ★ごとに分割出力


# ──────────────────────────────────────────────────────────────────────────
# ソート / 集計ルール
# 画面表示とバッチ出力の両方から使うため、UI から分離しておく。
# ──────────────────────────────────────────────────────────────────────────


_BATCH_PRESETS: List[_BatchPreset] = [
    _BatchPreset("SS — Uncleared All",                   "ss", "", True,  "star_asc", "", False),
    _BatchPreset("SS — Uncleared per ★",                 "ss", "", True,  "star_asc", "",    True),
    _BatchPreset("SS — High PP per ★",                   "ss", "", False, "pp_high",  "",    True),
    _BatchPreset("BL — Uncleared All",                   "bl", "", True,  "star_asc", "", False),
    _BatchPreset("BL — Uncleared per ★",                 "bl", "", True,  "star_asc", "",    True),
    _BatchPreset("BL — High PP per ★",                   "bl", "", False, "pp_high",  "",    True),
    _BatchPreset("AccSaber — Uncleared per Category", "rl", "", True,  "star_asc", "",    True),
    _BatchPreset("AccSaber — High AP per Category",   "rl", "", False, "ap_high",  "",    True),
    _BatchPreset("AccSaber — Oldest Played per Category", "rl", "", False, "playtime_asc", "", True),
]


def _text_sort_key() -> Callable[[str], object]:
    """表の文字の列（QTableWidgetItem の比較）と同じ順にするキーを作る。"""
    return cmp_to_key(QCollator().compare)


def _bl_watched_sort_value(entry: MapEntry) -> int:
    """BL の Watched 列の並べ替えの値。BeatLeader に無い譜面は実際の 0 回より小さく扱う。"""
    return entry.beatleader_replays_watched if entry.bl_leaderboard_id or entry.beatleader_page_url else -1


def _sort_entries(
    entries: List[MapEntry],
    sort_mode: str,
    mapper_played_counts: Optional[Dict[str, int]] = None,
    memo_keys: Optional[Dict[str, Tuple[int, int]]] = None,
    score_service: str = "",
) -> List[MapEntry]:
    """sort_mode に従って MapEntry をソートした新しいリストを返す。

    memo_keys は memo_* のときに使う {ハッシュ（大文字）: (区分, 更新日時)}。表の表示もこの順に従う。
    """
    result = list(entries)
    if sort_mode == "playlist_order":
        # Open モード：読み込んだプレイリストの曲順を保つ
        return result
    if sort_mode in ("memo_desc", "memo_asc"):
        # 区分の順は向きによらず同じで、更新日時だけを反転する
        sign = -1 if sort_mode == "memo_desc" else 1
        keys = memo_keys or {}

        def memo_key(e: MapEntry) -> Tuple[int, int, str]:
            group, updated = keys.get((e.song_hash or "").upper(), (map_memo.SORT_NONE, 0))
            return (group, sign * updated, e.song_name.lower())

        result.sort(key=memo_key)
        return result
    text_key = _text_sort_key()
    if mapper_played_counts is None:
        mapper_played_counts = _build_bl_mapper_played_counts(entries)
    if sort_mode == "ss_pp_high":
        result.sort(key=lambda e: (-e.ss_player_pp, e.ss_stars, e.song_name.lower()))
    elif sort_mode == "ss_pp_low":
        result.sort(key=lambda e: (e.ss_player_pp, e.ss_stars, e.song_name.lower()))
    elif sort_mode == "ss_acc_high":
        result.sort(key=lambda e: (-e.ss_player_acc, e.ss_stars, e.song_name.lower()))
    elif sort_mode == "ss_acc_low":
        result.sort(key=lambda e: (e.ss_player_acc, e.ss_stars, e.song_name.lower()))
    elif sort_mode == "ss_rank_low":
        result.sort(key=lambda e: (e.ss_player_rank or 999999, e.ss_stars, e.song_name.lower()))
    elif sort_mode == "ss_rank_high":
        # 画面の表と同じ並び（未プレイは順位 999,999,999 として扱う → 大きい順では先頭）
        result.sort(key=lambda e: (-(e.ss_player_rank or 999_999_999), e.ss_stars, e.song_name.lower()))
    elif sort_mode == "ss_star_desc":
        result.sort(key=lambda e: (-e.ss_stars, e.song_name.lower()))
    elif sort_mode == "ss_star_asc":
        result.sort(key=lambda e: (e.ss_stars, e.song_name.lower()))
    elif sort_mode == "ss_played_desc":
        result.sort(key=lambda e: (0 if e.ss_played_at_ts > 0 else 1, -e.ss_played_at_ts if e.ss_played_at_ts > 0 else 0, e.song_name.lower()))
    elif sort_mode == "ss_played_asc":
        # 画面の表と同じ並び（未プレイは 0 → 古い順では先頭）
        result.sort(key=lambda e: (e.ss_played_at_ts, e.song_name.lower()))
    elif sort_mode == "bl_pp_high":
        result.sort(key=lambda e: (-e.bl_player_pp, e.bl_stars, e.song_name.lower()))
    elif sort_mode == "bl_pp_low":
        result.sort(key=lambda e: (e.bl_player_pp, e.bl_stars, e.song_name.lower()))
    elif sort_mode == "bl_acc_high":
        result.sort(key=lambda e: (-e.bl_player_acc, e.bl_stars, e.song_name.lower()))
    elif sort_mode == "bl_acc_low":
        result.sort(key=lambda e: (e.bl_player_acc, e.bl_stars, e.song_name.lower()))
    elif sort_mode == "bl_rank_low":
        result.sort(key=lambda e: (e.bl_player_rank or 999999, e.bl_stars, e.song_name.lower()))
    elif sort_mode == "bl_rank_high":
        # 画面の表と同じ並び（未プレイは順位 999,999,999 として扱う → 大きい順では先頭）
        result.sort(key=lambda e: (-(e.bl_player_rank or 999_999_999), e.bl_stars, e.song_name.lower()))
    elif sort_mode == "bl_star_desc":
        result.sort(key=lambda e: (-e.bl_stars, e.song_name.lower()))
    elif sort_mode == "bl_star_asc":
        result.sort(key=lambda e: (e.bl_stars, e.song_name.lower()))
    elif sort_mode == "bl_played_desc":
        result.sort(key=lambda e: (0 if e.bl_played_at_ts > 0 else 1, -e.bl_played_at_ts if e.bl_played_at_ts > 0 else 0, e.song_name.lower()))
    elif sort_mode == "bl_played_asc":
        # 画面の表と同じ並び（未プレイは 0 → 古い順では先頭）
        result.sort(key=lambda e: (e.bl_played_at_ts, e.song_name.lower()))
    elif sort_mode == "acc_ap_high":
        result.sort(key=lambda e: (-e.acc_ap_value, e.acc_complexity_value, e.song_name.lower()))
    elif sort_mode == "acc_ap_low":
        result.sort(key=lambda e: (e.acc_ap_value, e.acc_complexity_value, e.song_name.lower()))
    elif sort_mode == "accsvc_acc_high":
        result.sort(key=lambda e: (-e.acc_player_acc, e.acc_complexity_value, e.song_name.lower()))
    elif sort_mode == "accsvc_acc_low":
        result.sort(key=lambda e: (e.acc_player_acc, e.acc_complexity_value, e.song_name.lower()))
    elif sort_mode == "acc_rank_low":
        result.sort(key=lambda e: (e.acc_player_rank_value or 999999, e.acc_complexity_value, e.song_name.lower()))
    elif sort_mode == "acc_rank_high":
        # 画面の表と同じ並び（未プレイは順位 999,999,999 として扱う → 大きい順では先頭）
        result.sort(key=lambda e: (-(e.acc_player_rank_value or 999_999_999), e.acc_complexity_value, e.song_name.lower()))
    elif sort_mode == "acc_complexity_desc":
        result.sort(key=lambda e: (-e.acc_complexity_value, e.song_name.lower()))
    elif sort_mode == "acc_complexity_asc":
        result.sort(key=lambda e: (e.acc_complexity_value, e.song_name.lower()))
    elif sort_mode == "acc_cat_desc":
        result.sort(key=lambda e: e.acc_category_value.lower(), reverse=True)
    elif sort_mode == "acc_cat_asc":
        result.sort(key=lambda e: e.acc_category_value.lower())
    elif sort_mode == "acc_played_desc":
        result.sort(key=lambda e: (0 if e.acc_played_at_ts > 0 else 1, -e.acc_played_at_ts if e.acc_played_at_ts > 0 else 0, e.song_name.lower()))
    elif sort_mode == "acc_played_asc":
        # 画面の表と同じ並び（未プレイは 0 → 古い順では先頭）
        result.sort(key=lambda e: (e.acc_played_at_ts, e.song_name.lower()))
    elif sort_mode == "rl_ap_high":
        result.sort(key=lambda e: (-e.rl_ap_value, e.rl_complexity_value, e.song_name.lower()))
    elif sort_mode == "rl_ap_low":
        result.sort(key=lambda e: (e.rl_ap_value, e.rl_complexity_value, e.song_name.lower()))
    elif sort_mode == "rl_acc_high":
        result.sort(key=lambda e: (-e.rl_player_acc, e.rl_complexity_value, e.song_name.lower()))
    elif sort_mode == "rl_acc_low":
        result.sort(key=lambda e: (e.rl_player_acc, e.rl_complexity_value, e.song_name.lower()))
    elif sort_mode == "rl_rank_low":
        result.sort(key=lambda e: (e.rl_player_rank_value or 999999, e.rl_complexity_value, e.song_name.lower()))
    elif sort_mode == "rl_rank_high":
        # 画面の表と同じ並び（未プレイは順位 999,999,999 として扱う → 大きい順では先頭）
        result.sort(key=lambda e: (-(e.rl_player_rank_value or 999_999_999), e.rl_complexity_value, e.song_name.lower()))
    elif sort_mode == "rl_complexity_desc":
        result.sort(key=lambda e: (-e.rl_complexity_value, e.song_name.lower()))
    elif sort_mode == "rl_complexity_asc":
        result.sort(key=lambda e: (e.rl_complexity_value, e.song_name.lower()))
    elif sort_mode == "rl_cat_desc":
        result.sort(key=lambda e: e.rl_category_value.lower(), reverse=True)
    elif sort_mode == "rl_cat_asc":
        result.sort(key=lambda e: e.rl_category_value.lower())
    elif sort_mode == "rl_played_desc":
        result.sort(key=lambda e: (0 if e.rl_played_at_ts > 0 else 1, -e.rl_played_at_ts if e.rl_played_at_ts > 0 else 0, e.song_name.lower()))
    elif sort_mode == "rl_played_asc":
        # 画面の表と同じ並び（未プレイは 0 → 古い順では先頭）
        result.sort(key=lambda e: (e.rl_played_at_ts, e.song_name.lower()))
    elif sort_mode == "pp_high":
        result.sort(key=lambda e: (-e.player_pp, e.stars, e.song_name))
    elif sort_mode == "pp_low":
        result.sort(key=lambda e: (e.player_pp, e.stars, e.song_name))
    elif sort_mode == "ap_high":
        result.sort(key=lambda e: (-e.acc_rl_ap, e.stars, e.song_name))
    elif sort_mode == "ap_low":
        result.sort(key=lambda e: (e.acc_rl_ap, e.stars, e.song_name))
    elif sort_mode == "acc_high":
        result.sort(key=lambda e: (-e.player_acc, e.stars, e.song_name))
    elif sort_mode == "acc_low":
        result.sort(key=lambda e: (e.player_acc, e.stars, e.song_name))
    elif sort_mode == "rank_low":
        result.sort(key=lambda e: (e.player_rank or 999999, e.stars, e.song_name))
    elif sort_mode == "rank_high":
        result.sort(key=lambda e: (-(e.player_rank or 0), e.stars, e.song_name))
    elif sort_mode == "bs_rate_high":
        result.sort(key=lambda e: (-(_beatsaver_rating_percent(e) or -1), e.song_name.lower()))
    elif sort_mode == "bs_rate_low":
        result.sort(key=lambda e: ((_beatsaver_rating_percent(e) or -1), e.song_name.lower()))
    elif sort_mode == "bs_upvotes_high":
        result.sort(key=lambda e: (-_beatsaver_sort_value(e, e.beatsaver_upvotes), e.song_name.lower()))
    elif sort_mode == "bs_upvotes_low":
        result.sort(key=lambda e: (_beatsaver_sort_value(e, e.beatsaver_upvotes), e.song_name.lower()))
    elif sort_mode == "bs_downvotes_high":
        result.sort(key=lambda e: (-_beatsaver_sort_value(e, e.beatsaver_downvotes), e.song_name.lower()))
    elif sort_mode == "bs_downvotes_low":
        result.sort(key=lambda e: (_beatsaver_sort_value(e, e.beatsaver_downvotes), e.song_name.lower()))
    elif sort_mode == "star_desc":
        result.sort(key=lambda e: (-e.stars, e.song_name))
    elif sort_mode.rpartition("_")[0] in _FC_SORT_SERVICES:
        prefix, _, direction = sort_mode.rpartition("_")
        sign = -1 if direction == "desc" else 1
        service = _FC_SORT_SERVICES[prefix]
        # サービス指定のない一覧の SS の FC 順は、画面と同じく BL の FC を次の順にする。
        second = "beatleader" if service == "scoresaber" and not score_service else ""
        result.sort(key=lambda e: (
            sign * (2 * bool(_fc_text(e, service)) + bool(second and _fc_text(e, second))),
            e.stars, e.song_name))
    elif sort_mode == "fc_desc":
        result.sort(key=lambda e: (-int(bool(_fc_text(e, score_service))), e.stars, e.song_name))
    elif sort_mode == "fc_asc":
        result.sort(key=lambda e: (int(bool(_fc_text(e, score_service))), e.stars, e.song_name))
    elif sort_mode in ("mods_desc", "mods_asc"):
        result.sort(key=lambda e: text_key(_mods_text(e, score_service)), reverse=sort_mode == "mods_desc")
    elif sort_mode.rpartition("_")[0] in _METRIC_COLUMNS:
        field, _, direction = sort_mode.rpartition("_")
        result.sort(key=lambda e: _metric_value(e, field) or -1, reverse=direction == "desc")
    elif sort_mode in _MISS_SORT_COLUMNS:
        sign = -1 if sort_mode.endswith("_desc") else 1
        column = _MISS_SORT_COLUMNS[sort_mode]
        result.sort(key=lambda e: (sign * _stats_value(e, column, -1), e.stars, e.song_name.lower()))
    elif sort_mode in ("status_desc", "status_asc"):
        sign = -1 if sort_mode == "status_desc" else 1

        def status_key(e):
            cleared, nf, _ = _score_status(e, score_service)
            return sign * (2 if cleared else 1 if nf else 0), e.song_name.lower()

        result.sort(key=status_key)
    elif sort_mode == "song_desc":
        result.sort(key=lambda e: text_key(e.song_name), reverse=True)
    elif sort_mode == "song_asc":
        result.sort(key=lambda e: text_key(e.song_name))
    elif sort_mode in ("diff_desc", "diff_asc"):
        _dord = {"Easy": 1, "Normal": 3, "Hard": 5, "Expert": 7, "ExpertPlus": 9}
        result.sort(key=lambda e: (_dord.get(e.difficulty, 0), e.song_name.lower()), reverse=(sort_mode == "diff_desc"))
    elif sort_mode == "mode_desc":
        result.sort(key=lambda e: (-_MODE_ORDER.get(e.mode or "", 0), e.song_name.lower()))
    elif sort_mode == "mode_asc":
        result.sort(key=lambda e: (_MODE_ORDER.get(e.mode or "", 0), e.song_name.lower()))
    elif sort_mode == "cat_desc":
        result.sort(key=lambda e: e.acc_category.lower(), reverse=True)
    elif sort_mode == "cat_asc":
        result.sort(key=lambda e: e.acc_category.lower())
    elif sort_mode == "mapper_desc":
        result.sort(key=lambda e: text_key(e.mapper), reverse=True)
    elif sort_mode == "mapper_asc":
        result.sort(key=lambda e: text_key(e.mapper))
    elif sort_mode == "author_desc":
        result.sort(key=lambda e: text_key(e.song_author), reverse=True)
    elif sort_mode == "author_asc":
        result.sort(key=lambda e: text_key(e.song_author))
    elif sort_mode == "date_desc":
        result.sort(
            key=lambda e: (
                0 if e.source_date_ts > 0 else 1,
                -e.source_date_ts if e.source_date_ts > 0 else 0,
                e.song_name.lower(),
            )
        )
    elif sort_mode == "date_asc":
        # 画面の表と同じ並び（日付なしは -1 → 古い順では先頭）
        result.sort(key=lambda e: (e.source_date_ts if e.source_date_ts > 0 else -1, e.song_name.lower()))
    elif sort_mode == "duration_desc":
        result.sort(key=lambda e: (-e.duration_seconds, e.song_name.lower()))
    elif sort_mode == "duration_asc":
        result.sort(key=lambda e: (e.duration_seconds, e.song_name.lower()))
    elif sort_mode == "bl_watched_desc":
        result.sort(key=lambda e: (-_bl_watched_sort_value(e), e.song_name.lower()))
    elif sort_mode == "bl_watched_asc":
        result.sort(key=lambda e: (_bl_watched_sort_value(e), e.song_name.lower()))
    elif sort_mode == "bl_mapper_played_desc":
        result.sort(key=lambda e: (-_bl_mapper_played_count_value(e, mapper_played_counts), e.mapper.lower(), e.song_name.lower()))
    elif sort_mode == "bl_mapper_played_asc":
        result.sort(key=lambda e: (_bl_mapper_played_count_value(e, mapper_played_counts), e.mapper.lower(), e.song_name.lower()))
    elif sort_mode == "bl_maps_played_desc":
        # 画面の表（_played_status_item）と同じ値で並べる
        result.sort(key=lambda e: (-_bl_maps_played_sort_value(e), e.song_name.lower()))
    elif sort_mode == "bl_maps_played_asc":
        result.sort(key=lambda e: (_bl_maps_played_sort_value(e), e.song_name.lower()))
    elif sort_mode == "bl_maps_watched_desc":
        result.sort(key=lambda e: (-_bl_watched_sort_value(e), e.song_name.lower()))
    elif sort_mode == "bl_maps_watched_asc":
        result.sort(key=lambda e: (_bl_watched_sort_value(e), e.song_name.lower()))
    elif sort_mode == "playtime_desc":
        result.sort(
            key=lambda e: (
                0 if e.cleared else 1 if e.nf_clear else 2,
                -e.played_at_ts if e.cleared else 0,
                e.song_name.lower(),
            )
        )
    elif sort_mode == "playtime_asc":
        result.sort(
            key=lambda e: (
                0 if not e.played else 1 if e.nf_clear and not e.cleared else 2,
                e.played_at_ts if e.cleared else 0,
                e.song_name.lower(),
            )
        )
    else:
        result.sort(key=lambda e: (e.stars, e.song_name))
    return result


def _build_bl_mapper_played_counts(entries: List[MapEntry]) -> Dict[str, int]:
    """BeatLeader プレイ済み譜面数を mapper 名ごとに集計する。"""
    counts: Dict[str, int] = {}
    for entry in entries:
        mapper = str(entry.mapper or "").strip()
        if not mapper or not _bl_has_played_score(entry):
            continue
        counts[mapper] = counts.get(mapper, 0) + 1
    return counts


def _bl_mapper_played_count_value(entry: MapEntry, counts: Dict[str, int]) -> int:
    """対象 entry の mapper に対応する集計値を返す。"""
    mapper = str(entry.mapper or "").strip()
    if not mapper:
        return -1
    return counts.get(mapper, 0)


def _load_bl_mapper_played_counts_from_cache(steam_id: Optional[str]) -> Dict[str, int]:
    """保存済み Mapper Played キャッシュを正規化して読み込む。"""
    if not steam_id:
        return {}
    cache_data = load_bl_mapper_played_cache(steam_id)
    if not isinstance(cache_data, dict):
        return {}
    counts = cache_data.get("counts")
    if not isinstance(counts, dict):
        return {}
    normalized: Dict[str, int] = {}
    for mapper, count in counts.items():
        mapper_name = str(mapper or "").strip()
        if not mapper_name:
            continue
        try:
            count_value = int(count)
        except (TypeError, ValueError):
            continue
        if count_value > 0:
            normalized[mapper_name] = count_value
    return normalized


# BeatLeader の played 判定は複数ソース由来の値を跨いで使うため、
# UI 側ではこの helper 経由で揃えて扱う。
def _bl_effective_played_at_ts(entry: MapEntry) -> int:
    """BeatLeader 由来の実効 played_at_ts を返す。"""
    if entry.bl_played_at_ts > 0:
        return entry.bl_played_at_ts
    if entry.source == "beatleader" or entry.score_source == "BL":
        return entry.played_at_ts
    return 0


def _bl_has_played_score(entry: MapEntry) -> bool:
    """BeatLeader 側でプレイ済みとみなせるかを返す。"""
    if _bl_effective_played_at_ts(entry) > 0:
        return True
    if entry.played and (entry.source == "beatleader" or entry.score_source == "BL"):
        return True
    return False


def _filter_highest_difficulty_only(entries: List[MapEntry]) -> List[MapEntry]:
    """同一曲につき最高難易度の1譜面のみを残す。

    難易度が同じ場合はモード優先順 (2S > 1S > NA > 90° > 360° > LAW) で選択し、
    それも同じ場合はスター値の高い方を残す。
    """
    best_by_key: Dict[str, Tuple[int, int, float, MapEntry]] = {}
    for entry in entries:
        song_key = entry.song_hash.upper() or "\t".join([
            entry.song_name,
            entry.song_author,
            entry.mapper,
        ]).lower()
        candidate = (
            _DIFF_ORDER.get(entry.difficulty, 0),
            _MODE_ORDER.get(entry.mode or "", 0),
            entry.stars,
            entry,
        )
        current = best_by_key.get(song_key)
        if current is None or candidate[:3] > current[:3]:
            best_by_key[song_key] = candidate
    return [
        entry for entry in entries
        if best_by_key[entry.song_hash.upper() or "\t".join([
            entry.song_name,
            entry.song_author,
            entry.mapper,
        ]).lower()][3] is entry
    ]


# BatchConfig は「ロード条件」と「表示後フィルタ」の両方を保持する。
# ここで UI と同じ条件に揃えておくことで、Export 結果のズレを防ぐ。
def _apply_config_filter(
    maps: List[MapEntry],
    cfg: "_BatchConfig",
    mapper_played_counts: Optional[Dict[str, int]] = None,
) -> List[MapEntry]:
    """_BatchConfig のフィルタ条件をマップリストに適用してソート済みリストを返す。"""
    q = cfg.song_filter.lower() if cfg.song_filter else ""
    keywords = q.split() if q else []
    if mapper_played_counts is None:
        mapper_played_counts = {}
    result: List[MapEntry] = []
    for e in maps:
        if keywords:
            targets = (e.song_name.lower(), e.song_author.lower(), e.mapper.lower())
            if not all(any(kw in t for t in targets) for kw in keywords):
                continue
        # BeatSaver（Maps）は画面でも★の範囲で絞らない（多くは stars=0 で、絞ると空になる）
        if cfg.source != "bs" and (e.stars < cfg.star_min or e.stars >= cfg.star_max):
            continue
        if cfg.mapper_played_min > 0 and _bl_mapper_played_count_value(e, mapper_played_counts) < cfg.mapper_played_min:
            continue
        if e.pending:
            if not cfg.show_queued:
                continue
        else:
            if e.cleared and not cfg.show_cleared:
                continue
            if e.nf_clear and not cfg.show_nf:
                continue
            if not e.played and not cfg.show_unplayed:
                continue
        if cfg.source in ("rl", "acc"):
            if e.acc_category == "true" and not cfg.cat_true:
                continue
            if e.acc_category == "standard" and not cfg.cat_standard:
                continue
            if e.acc_category == "tech" and not cfg.cat_tech:
                continue
        result.append(e)
    if cfg.highest_diff_only:
        result = _filter_highest_difficulty_only(result)
    if cfg.sorts_by_reweight:
        period = cfg.reweight_period
        if period not in dict(load_periods(_CACHE_DIR)):
            raise ValueError(ui_text("Reweight data unavailable: ", "リウェイトの記録がありません: ") + str(period))
        charts = load_charts(_CACHE_DIR)
        stars = load_stars(_CACHE_DIR)
        if period == PPV3_PERIOD and not all(stars):
            raise ValueError(ui_text("Both PPv2.9 and PPv3 stars are required.",
                                     "PPv2.9 と PPv3 の両方の★が必要です。"))
        # _StarDeltaItem と同じ順序。増減のない記録（0.00）と未取得を区別する。
        ranked, missing = [], []
        for entry in result:
            delta = star_delta(charts, stars, period, entry.song_hash, entry.mode, entry.difficulty)
            if delta is None:
                missing.append(entry)
            else:
                ranked.append((delta, entry))
        ranked.sort(key=lambda pair: (pair[0], pair[1].song_name.lower()),
                    reverse=cfg.sort_mode == "reweight_desc")
        return [entry for _, entry in ranked] + sorted(missing, key=lambda e: e.song_name.lower())
    return _sort_entries(result, cfg.sort_mode, mapper_played_counts,
                         score_service=_SOURCE_SCORE_SERVICES.get(cfg.source, ""))


def _pregenerate_covers(configs: "List[_BatchConfig]") -> Dict[str, str]:
    """必要なカバー画像を事前生成してキャッシュ辞書を返す（メインスレッドで呼ぶこと）。"""
    cache: Dict[str, str] = {}
    for cfg in configs:
        sd = _sort_dir_from_mode(cfg.sort_mode)
        if cfg.split_mode == "star":
            for si in range(21):
                key = f"star:{si}:{sd}:{cfg.source}"
                if key not in cache:
                    cache[key] = _make_playlist_cover("star", str(si), sd, cfg.source)
        elif cfg.split_mode == "category":
            for cat in ("true", "standard", "tech", "unknown"):
                key = f"cat:{cat}:{sd}:{cfg.source}"
                if key not in cache:
                    cache[key] = _make_playlist_cover(cat, "", sd, cfg.source)
        else:
            if cfg.source in ("rl", "acc"):
                # RL/Acc single: cat フラグが1つだけ True ならそのカテゴリテキストを使用
                _rl_cats = [c for c, f in [("true", cfg.cat_true), ("standard", cfg.cat_standard), ("tech", cfg.cat_tech)] if f]
                _rl_ct = _rl_cats[0] if len(_rl_cats) == 1 else "default"
                key = f"acc_single:{cfg.source}:{_rl_ct}:{sd}"
                if key not in cache:
                    cache[key] = _make_playlist_cover(_rl_ct, "", sd, cfg.source)
            else:
                key = f"default:{sd}:{cfg.source}"
                if key not in cache:
                    cache[key] = _make_playlist_cover("default", "", sd, cfg.source)
    return cache


def _config_export_tag(cfg: "_BatchConfig") -> str:
    """_BatchConfig のフィルタ・ソート条件からファイル名タグを生成する。"""
    parts: List[str] = []
    status_tag = _status_filter_tag(
        cfg.show_cleared,
        cfg.show_nf,
        cfg.show_unplayed,
        cfg.show_queued,
    )
    if status_tag is not None:
        parts.append(status_tag)
    if cfg.star_min > 0.0 or cfg.star_max < 20.0:
        parts.append(f"star{cfg.star_min:g}-{cfg.star_max:g}")
    if cfg.source in ("rl", "acc"):
        cats = [n for flag, n in [(cfg.cat_true, "T"), (cfg.cat_standard, "S"), (cfg.cat_tech, "Tc")] if flag]
        if len(cats) < 3:
            parts.append("+".join(cats) if cats else "nocat")
    if cfg.song_filter:
        safe_q = re.sub(r'[\\/:*?"<>|]', '', cfg.song_filter).strip().replace(' ', '-')[:20]
        if safe_q:
            parts.append(safe_q)
    if cfg.source == "bs":
        if cfg.bs_query:
            safe_bs_q = re.sub(r'[\\/:*?"<>|]', '', cfg.bs_query).strip().replace(' ', '-')[:20]
            if safe_bs_q:
                parts.append(f"q-{safe_bs_q}")
        if cfg.bs_min_rating > 0:
            parts.append(f"rate{cfg.bs_min_rating}")
        if cfg.bs_min_votes > 0:
            parts.append(f"votes{cfg.bs_min_votes}")
    _sort_tags = {
        "star_asc": "StarAsc", "star_desc": "StarDesc",
        "date_desc": "DateDesc", "date_asc": "DateAsc",
        "duration_desc": "DurationDesc", "duration_asc": "DurationAsc",
        "bl_watched_desc": "BLWatchedDesc", "bl_watched_asc": "BLWatchedAsc",
        "bl_maps_played_desc": "BLMapsPlayedDesc", "bl_maps_played_asc": "BLMapsPlayedAsc",
        "bl_maps_watched_desc": "BLMapsWatchedDesc", "bl_maps_watched_asc": "BLMapsWatchedAsc",
        "playtime_desc": "PlayedDesc", "playtime_asc": "PlayedAsc",
        "pp_high": "PPDesc", "pp_low": "PPAsc",
        "ap_high": "APDesc", "ap_low": "APAsc",
        "acc_high": "AccDesc", "acc_low": "AccAsc",
        "rank_low": "RankAsc", "rank_high": "RankDesc",
        "fc_desc": "FCDesc", "fc_asc": "FCAsc",
        "status_desc": "StsDesc", "status_asc": "StsAsc",
        "song_desc": "SongDesc", "song_asc": "SongAsc",
        "diff_desc": "DiffDesc", "diff_asc": "DiffAsc",
        "mode_desc": "ModeDesc", "mode_asc": "ModeAsc",
        "cat_desc": "CatDesc", "cat_asc": "CatAsc",
        "mapper_desc": "MapperDesc", "mapper_asc": "MapperAsc",
        "author_desc": "AuthorDesc", "author_asc": "AuthorAsc",
        **{f"{k}_{d}": k.upper() + d.title() for k in _METRIC_COLUMNS for d in ("asc", "desc")},
        **{f"{k}_{d}": k.split("_")[0].upper() + "FC" + d.title()
           for k in _FC_SORT_SERVICES for d in ("asc", "desc")},
        "ss_miss_desc": "SSMissDesc", "ss_miss_asc": "SSMissAsc",
        "bl_miss_desc": "BLMissDesc", "bl_miss_asc": "BLMissAsc",
        "rl_miss_desc": "AccSaberMissDesc", "rl_miss_asc": "AccSaberMissAsc",
        "mods_desc": "ModsDesc", "mods_asc": "ModsAsc",
    }
    if cfg.sorts_by_reweight:
        direction = "Desc" if cfg.sort_mode == "reweight_desc" else "Asc"
        parts.append(f"Reweight-{cfg.reweight_period}-{direction}")
    else:
        parts.append(_sort_tags.get(cfg.sort_mode, cfg.sort_mode))
    return "_".join(parts)


def _split_start_of_week(ts: int) -> Optional[datetime]:
    """指定日時を含む週の開始日時を返す。"""
    if ts <= 0:
        return None
    dt = datetime.fromtimestamp(ts)
    start = dt - timedelta(days=dt.weekday())
    return start.replace(hour=0, minute=0, second=0, microsecond=0)


def _split_start_of_month(ts: int) -> Optional[datetime]:
    """指定日時を含む月の開始日時を返す。"""
    if ts <= 0:
        return None
    dt = datetime.fromtimestamp(ts)
    return dt.replace(day=1, hour=0, minute=0, second=0, microsecond=0)


def _split_end_of_month(start: datetime) -> datetime:
    """月初日時からその月の最終日を返す。"""
    if start.month == 12:
        next_month = start.replace(year=start.year + 1, month=1, day=1)
    else:
        next_month = start.replace(month=start.month + 1, day=1)
    return next_month - timedelta(days=1)


def _group_entries_by_week(entries: List[MapEntry]) -> Dict[Optional[datetime], List[MapEntry]]:
    """entries を source_date_ts 基準の週ごとにグループ化する。"""
    groups: Dict[Optional[datetime], List[MapEntry]] = {}
    for entry in entries:
        groups.setdefault(_split_start_of_week(entry.source_date_ts), []).append(entry)
    return groups


def _group_entries_by_month(entries: List[MapEntry]) -> Dict[Optional[datetime], List[MapEntry]]:
    """entries を source_date_ts 基準の月ごとにグループ化する。"""
    groups: Dict[Optional[datetime], List[MapEntry]] = {}
    for entry in entries:
        groups.setdefault(_split_start_of_month(entry.source_date_ts), []).append(entry)
    return groups


def _sort_period_group_keys(keys: List[Optional[datetime]]) -> List[Optional[datetime]]:
    """週/月グループキーを None を末尾にして昇順整列する。"""
    return sorted(keys, key=lambda key: (key is None, key or datetime.min))


_SORT_SYMBOL: Dict[str, str] = {
    "star_asc":      "★↑",
    "star_desc":     "★↓",
    "date_desc":     "Date↓",
    "date_asc":      "Date↑",
    "duration_desc": "Len↓",
    "duration_asc":  "Len↑",
    "bl_watched_desc": "BLWatched↓",
    "bl_watched_asc":  "BLWatched↑",
    "bl_mapper_played_desc": "MapperPlayed↓",
    "bl_mapper_played_asc":  "MapperPlayed↑",
    "bl_maps_played_desc": "BLPlayed↓",
    "bl_maps_played_asc":  "BLPlayed↑",
    "bl_maps_watched_desc": "BLWatched↓",
    "bl_maps_watched_asc":  "BLWatched↑",
    "playtime_desc": "Played↓",
    "playtime_asc":  "Played↑",
    "pp_high":       "PP↓",
    "pp_low":        "PP↑",
    "ap_high":       "AP↓",
    "ap_low":        "AP↑",
    "acc_high":      "Acc↓",
    "acc_low":       "Acc↑",
    "rank_low":      "Rank↑",
    "rank_high":     "Rank↓",
    "bs_rate_high":  "Rate↓",
    "bs_rate_low":   "Rate↑",
    "bs_upvotes_high": "⇧Votes↓",
    "bs_upvotes_low":  "⇧Votes↑",
    "bs_downvotes_high": "⇩Votes↓",
    "bs_downvotes_low":  "⇩Votes↑",
    "fc_desc":       "FC↓",
    "fc_asc":        "FC↑",
    "status_desc":   "Sts↓",
    "status_asc":    "Sts↑",
    "song_desc":     "Song↓",
    "song_asc":      "Song↑",
    "diff_desc":     "Diff↓",
    "diff_asc":      "Diff↑",
    "mode_desc":     "Mode↓",
    "mode_asc":      "Mode↑",
    "cat_desc":      "Cat↓",
    "cat_asc":       "Cat↑",
    "mapper_desc":   "Mapper↓",
    "mapper_asc":    "Mapper↑",
    "author_desc":   "Author↓",
    "author_asc":    "Author↑",
    **{f"{k}_{d}": k.upper() + arrow for k in ("njs", "nps", "bpm") for d, arrow in (("asc", "↑"), ("desc", "↓"))},
    **{f"{svc}_fc_{d}": svc.upper() + " FC" + arrow for svc in ("ss", "bl", "rl")
       for d, arrow in (("asc", "↑"), ("desc", "↓"))},
    "ss_miss_desc":  "Miss↓",
    "ss_miss_asc":   "Miss↑",
    "bl_miss_desc":  "Miss↓",
    "bl_miss_asc":   "Miss↑",
    "rl_miss_desc":  "Miss↓",
    "rl_miss_asc":   "Miss↑",
    "mods_desc":     "Mods↓",
    "mods_asc":      "Mods↑",
}
_CAT_LABEL: Dict[str, str] = {
    "true": "True", "standard": "Standard", "tech": "Tech",
}
_SRC_LABEL: Dict[str, str] = {
    "ss": "SS", "bl": "BL", "rl": "RL", "acc": "Acc",
}


def _sort_indicator_from_mode(sort_mode: str, service: str = "") -> Tuple[int, Qt.SortOrder]:
    """sort_mode に対応する列番号と Qt ソート順を返す。"""
    sort_col_map = {
        "reweight_desc": (_STAR_DELTA_COL, Qt.SortOrder.DescendingOrder),
        "reweight_asc": (_STAR_DELTA_COL, Qt.SortOrder.AscendingOrder),
        "status_desc": (_COL_STATUS, Qt.SortOrder.DescendingOrder),
        "status_asc": (_COL_STATUS, Qt.SortOrder.AscendingOrder),
        "song_desc": (_COL_SONG, Qt.SortOrder.DescendingOrder),
        "song_asc": (_COL_SONG, Qt.SortOrder.AscendingOrder),
        "memo_desc": (_COL_MEMO, Qt.SortOrder.DescendingOrder),
        "memo_asc": (_COL_MEMO, Qt.SortOrder.AscendingOrder),
        "date_desc": (_COL_SOURCE_DATE, Qt.SortOrder.DescendingOrder),
        "date_asc": (_COL_SOURCE_DATE, Qt.SortOrder.AscendingOrder),
        "duration_desc": (_COL_DURATION, Qt.SortOrder.DescendingOrder),
        "duration_asc": (_COL_DURATION, Qt.SortOrder.AscendingOrder),
        "ss_played_desc": (_COL_SS_PLAYED, Qt.SortOrder.DescendingOrder),
        "ss_played_asc": (_COL_SS_PLAYED, Qt.SortOrder.AscendingOrder),
        "ss_rank_low": (_COL_SS_RANK, Qt.SortOrder.AscendingOrder),
        "ss_rank_high": (_COL_SS_RANK, Qt.SortOrder.DescendingOrder),
        "ss_star_asc": (_COL_SS_STARS, Qt.SortOrder.AscendingOrder),
        "ss_star_desc": (_COL_SS_STARS, Qt.SortOrder.DescendingOrder),
        "ss_acc_high": (_COL_SS_ACC, Qt.SortOrder.DescendingOrder),
        "ss_acc_low": (_COL_SS_ACC, Qt.SortOrder.AscendingOrder),
        "ss_pp_high": (_COL_SS_PP, Qt.SortOrder.DescendingOrder),
        "ss_pp_low": (_COL_SS_PP, Qt.SortOrder.AscendingOrder),
        "bl_played_desc": (_COL_BL_PLAYED, Qt.SortOrder.DescendingOrder),
        "bl_played_asc": (_COL_BL_PLAYED, Qt.SortOrder.AscendingOrder),
        "bl_rank_low": (_COL_BL_RANK, Qt.SortOrder.AscendingOrder),
        "bl_rank_high": (_COL_BL_RANK, Qt.SortOrder.DescendingOrder),
        "bl_star_asc": (_COL_BL_STARS, Qt.SortOrder.AscendingOrder),
        "bl_star_desc": (_COL_BL_STARS, Qt.SortOrder.DescendingOrder),
        "bl_acc_high": (_COL_BL_ACC, Qt.SortOrder.DescendingOrder),
        "bl_acc_low": (_COL_BL_ACC, Qt.SortOrder.AscendingOrder),
        "bl_pp_high": (_COL_BL_PP, Qt.SortOrder.DescendingOrder),
        "bl_pp_low": (_COL_BL_PP, Qt.SortOrder.AscendingOrder),
        "bl_watched_desc": (_COL_BL_WATCHED, Qt.SortOrder.DescendingOrder),
        "bl_watched_asc": (_COL_BL_WATCHED, Qt.SortOrder.AscendingOrder),
        "bl_mapper_played_desc": (_COL_BL_MAPPER_PLAYED, Qt.SortOrder.DescendingOrder),
        "bl_mapper_played_asc": (_COL_BL_MAPPER_PLAYED, Qt.SortOrder.AscendingOrder),
        "bl_maps_played_desc": (_COL_BL_MAPS_PLAYED, Qt.SortOrder.DescendingOrder),
        "bl_maps_played_asc": (_COL_BL_MAPS_PLAYED, Qt.SortOrder.AscendingOrder),
        "bl_maps_watched_desc": (_COL_BL_MAPS_WATCHED, Qt.SortOrder.DescendingOrder),
        "bl_maps_watched_asc": (_COL_BL_MAPS_WATCHED, Qt.SortOrder.AscendingOrder),
        "bl_attempts_desc": (_COL_BL_WATCHED, Qt.SortOrder.DescendingOrder),
        "bl_attempts_asc": (_COL_BL_WATCHED, Qt.SortOrder.AscendingOrder),
        "playtime_desc": (_COL_SS_PLAYED, Qt.SortOrder.DescendingOrder),
        "playtime_asc": (_COL_SS_PLAYED, Qt.SortOrder.AscendingOrder),
        "diff_desc": (_COL_DIFF, Qt.SortOrder.DescendingOrder),
        "diff_asc": (_COL_DIFF, Qt.SortOrder.AscendingOrder),
        "mode_desc": (_COL_MODE, Qt.SortOrder.DescendingOrder),
        "mode_asc": (_COL_MODE, Qt.SortOrder.AscendingOrder),
        "cat_desc": (_COL_ACC_CAT, Qt.SortOrder.DescendingOrder),
        "cat_asc": (_COL_ACC_CAT, Qt.SortOrder.AscendingOrder),
        "acc_played_desc": (_COL_ACC_PLAYED, Qt.SortOrder.DescendingOrder),
        "acc_played_asc": (_COL_ACC_PLAYED, Qt.SortOrder.AscendingOrder),
        "acc_cat_desc": (_COL_ACC_CAT, Qt.SortOrder.DescendingOrder),
        "acc_cat_asc": (_COL_ACC_CAT, Qt.SortOrder.AscendingOrder),
        "acc_complexity_desc": (_COL_ACC_COMPLEXITY, Qt.SortOrder.DescendingOrder),
        "acc_complexity_asc": (_COL_ACC_COMPLEXITY, Qt.SortOrder.AscendingOrder),
        "accsvc_acc_high": (_COL_ACC_ACC, Qt.SortOrder.DescendingOrder),
        "accsvc_acc_low": (_COL_ACC_ACC, Qt.SortOrder.AscendingOrder),
        "acc_ap_high": (_COL_ACC_AP, Qt.SortOrder.DescendingOrder),
        "acc_ap_low": (_COL_ACC_AP, Qt.SortOrder.AscendingOrder),
        "acc_rank_low": (_COL_ACC_RANK, Qt.SortOrder.AscendingOrder),
        "acc_rank_high": (_COL_ACC_RANK, Qt.SortOrder.DescendingOrder),
        "rl_played_desc": (_COL_RL_PLAYED, Qt.SortOrder.DescendingOrder),
        "rl_played_asc": (_COL_RL_PLAYED, Qt.SortOrder.AscendingOrder),
        "rl_cat_desc": (_COL_RL_CAT, Qt.SortOrder.DescendingOrder),
        "rl_cat_asc": (_COL_RL_CAT, Qt.SortOrder.AscendingOrder),
        "rl_complexity_desc": (_COL_RL_COMPLEXITY, Qt.SortOrder.DescendingOrder),
        "rl_complexity_asc": (_COL_RL_COMPLEXITY, Qt.SortOrder.AscendingOrder),
        "rl_acc_high": (_COL_RL_ACC, Qt.SortOrder.DescendingOrder),
        "rl_acc_low": (_COL_RL_ACC, Qt.SortOrder.AscendingOrder),
        "rl_ap_high": (_COL_RL_AP, Qt.SortOrder.DescendingOrder),
        "rl_ap_low": (_COL_RL_AP, Qt.SortOrder.AscendingOrder),
        "rl_rank_low": (_COL_RL_RANK, Qt.SortOrder.AscendingOrder),
        "rl_rank_high": (_COL_RL_RANK, Qt.SortOrder.DescendingOrder),
        "pp_high": (_COL_SS_PP, Qt.SortOrder.DescendingOrder),
        "pp_low": (_COL_SS_PP, Qt.SortOrder.AscendingOrder),
        "ap_high": (_COL_ACC_AP, Qt.SortOrder.DescendingOrder),
        "ap_low": (_COL_ACC_AP, Qt.SortOrder.AscendingOrder),
        "acc_high": (_COL_SS_ACC, Qt.SortOrder.DescendingOrder),
        "acc_low": (_COL_SS_ACC, Qt.SortOrder.AscendingOrder),
        "rank_low": (_COL_SS_RANK, Qt.SortOrder.AscendingOrder),
        "rank_high": (_COL_SS_RANK, Qt.SortOrder.DescendingOrder),
        "bs_rate_high": (_COL_BS_RATE, Qt.SortOrder.DescendingOrder),
        "bs_rate_low": (_COL_BS_RATE, Qt.SortOrder.AscendingOrder),
        "bs_upvotes_high": (_COL_BS_UPVOTES, Qt.SortOrder.DescendingOrder),
        "bs_upvotes_low": (_COL_BS_UPVOTES, Qt.SortOrder.AscendingOrder),
        "bs_downvotes_high": (_COL_BS_DOWNVOTES, Qt.SortOrder.DescendingOrder),
        "bs_downvotes_low": (_COL_BS_DOWNVOTES, Qt.SortOrder.AscendingOrder),
        "star_asc": (_COL_SS_STARS, Qt.SortOrder.AscendingOrder),
        "star_desc": (_COL_SS_STARS, Qt.SortOrder.DescendingOrder),
        "fc_desc": (_FC_COLUMNS[service or "scoresaber"], Qt.SortOrder.DescendingOrder),
        "fc_asc": (_FC_COLUMNS[service or "scoresaber"], Qt.SortOrder.AscendingOrder),
        "mapper_desc": (_COL_MAPPER, Qt.SortOrder.DescendingOrder),
        "mapper_asc": (_COL_MAPPER, Qt.SortOrder.AscendingOrder),
        "author_desc": (_COL_AUTHOR, Qt.SortOrder.DescendingOrder),
        "author_asc": (_COL_AUTHOR, Qt.SortOrder.AscendingOrder),
    }
    if sort_mode == "playlist_order":
        return (-1, Qt.SortOrder.AscendingOrder)
    for prefix, col in _EXTRA_SORT_COLUMNS.items():
        if sort_mode in (f"{prefix}_desc", f"{prefix}_asc"):
            return (col, Qt.SortOrder.DescendingOrder if sort_mode.endswith("_desc") else Qt.SortOrder.AscendingOrder)
    return sort_col_map.get(sort_mode, (_COL_STATUS, Qt.SortOrder.DescendingOrder))


def _status_filter_tag(
    show_cleared: bool,
    show_nf: bool,
    show_unplayed: bool,
    show_queued: bool,
) -> Optional[str]:
    """ステータス絞り込み状態をファイル名用タグへ変換する。"""
    if show_cleared and show_nf and show_unplayed:
        if show_queued:
            return "+Q"
        return None

    parts: List[str] = []
    if show_cleared:
        parts.append("Cleared")
    if show_nf:
        parts.append("NF")
    if show_unplayed:
        parts.append("Unplayed")
    if show_queued:
        parts.append("Q")
    return "+".join(parts) if parts else "none"


def _playlist_title(
    cfg: "_BatchConfig",
    star_group: Optional[int] = None,
    category: Optional[str] = None,
    pp_mode: str = ss_realm.PPV2,
) -> str:
    """プレイリストタイトルを生成する。ScoreSaber の PPv3 のときだけ方式名を付ける。
    形式: {サービス}★{番号} / {サービス} {カテゴリ}  +  {フィルター(あれば)}  +  {ソート記号}
    """
    src = _SRC_LABEL.get(cfg.source, cfg.source.upper())
    if cfg.source == "ss" and pp_mode == ss_realm.PPV3:
        src = f"{src} PPv3"
    sort_sym = cfg.reweight_label or _SORT_SYMBOL.get(cfg.sort_mode, cfg.sort_mode)

    # --- カテゴリ / ★ 部分 ---
    if star_group is not None:
        head = f"{src}★{star_group}"
    elif category is not None:
        head = f"{src} {_CAT_LABEL.get(category, category.capitalize())}"
    else:  # single
        if cfg.source in ("rl", "acc"):
            rl_cats = [c for c, f in [("true", cfg.cat_true), ("standard", cfg.cat_standard), ("tech", cfg.cat_tech)] if f]
            if len(rl_cats) == 1:
                head = f"{src} {_CAT_LABEL.get(rl_cats[0], rl_cats[0].capitalize())}"
            else:
                head = src
        else:
            head = src

    # --- フィルター部分（全ステータスが有効な場合は省略）---
    filter_str = _status_filter_tag(
        cfg.show_cleared,
        cfg.show_nf,
        cfg.show_unplayed,
        cfg.show_queued,
    ) or ""

    if cfg.song_filter:
        filter_parts = [p for p in [filter_str, f'"{cfg.song_filter}"'] if p]
        filter_str = "+".join(filter_parts)

    parts = [p for p in [head, filter_str, sort_sym] if p]
    return " ".join(parts)


def _write_config_files(
    maps: List[MapEntry],
    cfg: "_BatchConfig",
    folder_path: Path,
    saved: List[str],
    errors: List[str],
    covers: Dict[str, str],
    pp_mode: str = ss_realm.PPV2,
) -> None:
    """_BatchConfig の split_mode に従ってファイルを書き出す。"""
    tag = _config_export_tag(cfg)
    src_pfx = _BATCH_SRC_PREFIX.get(cfg.source, cfg.source.upper())
    if cfg.source == "ss" and pp_mode == ss_realm.PPV3:
        src_pfx = f"{src_pfx}_PPv3"
    _legacy = {"All", "single", "split", "cat"}
    fname_base = "" if cfg.filename_base in _legacy else cfg.filename_base
    fbase = "_".join(p for p in [src_pfx, fname_base, tag] if p)
    if cfg.split_mode == "star":
        groups: Dict[int, List[MapEntry]] = {}
        for e in maps:
            si = max(1, math.floor(e.stars)) if e.stars > 0 else 0
            groups.setdefault(si, []).append(e)
        _sort_dir = _sort_dir_from_mode(cfg.sort_mode)
        for si in sorted(groups.keys()):
            fname = f"{fbase}_{si:02d}star.bplist"
            _img = covers.get(f"star:{si}:{_sort_dir}:{cfg.source}", "")
            bplist = _make_bplist(_playlist_title(cfg, star_group=si, pp_mode=pp_mode), groups[si], _img)
            (folder_path / fname).write_text(
                json.dumps(bplist, ensure_ascii=False, indent=2), encoding="utf-8"
            )
            saved.append(fname)
    elif cfg.split_mode == "category":
        cat_groups: Dict[str, List[MapEntry]] = {"true": [], "standard": [], "tech": []}
        for e in maps:
            cat = e.acc_category or "unknown"
            cat_groups.setdefault(cat, []).append(e)
        _sort_dir = _sort_dir_from_mode(cfg.sort_mode)
        for cat in sorted(cat_groups.keys()):
            fname = f"{fbase}_{cat.capitalize()}.bplist"
            _img = covers.get(f"cat:{cat}:{_sort_dir}:{cfg.source}", "")
            bplist = _make_bplist(_playlist_title(cfg, category=cat, pp_mode=pp_mode), cat_groups[cat], _img)
            (folder_path / fname).write_text(
                json.dumps(bplist, ensure_ascii=False, indent=2), encoding="utf-8"
            )
            saved.append(fname)
    elif cfg.split_mode == "week":
        week_groups: Dict[Optional[datetime], List[MapEntry]] = _group_entries_by_week(maps)
        _sort_dir = _sort_dir_from_mode(cfg.sort_mode)
        _img = covers.get(f"default:{_sort_dir}:{cfg.source}", "")
        for start in _sort_period_group_keys(list(week_groups.keys())):
            if start is None:
                fname = f"{fbase}_unknown-date.bplist"
                title = f"{_playlist_title(cfg, pp_mode=pp_mode)} Unknown Date"
            else:
                end = start + timedelta(days=6)
                fname = f"{fbase}_{start.strftime('%Y-%m-%d')}_to_{end.strftime('%Y-%m-%d')}.bplist"
                title = f"{_playlist_title(cfg, pp_mode=pp_mode)} {start.strftime('%Y-%m-%d')} to {end.strftime('%Y-%m-%d')}"
            bplist = _make_bplist(title, week_groups[start], _img)
            (folder_path / fname).write_text(
                json.dumps(bplist, ensure_ascii=False, indent=2), encoding="utf-8"
            )
            saved.append(fname)
    elif cfg.split_mode == "month":
        month_groups: Dict[Optional[datetime], List[MapEntry]] = _group_entries_by_month(maps)
        _sort_dir = _sort_dir_from_mode(cfg.sort_mode)
        _img = covers.get(f"default:{_sort_dir}:{cfg.source}", "")
        for start in _sort_period_group_keys(list(month_groups.keys())):
            if start is None:
                fname = f"{fbase}_unknown-date.bplist"
                title = f"{_playlist_title(cfg, pp_mode=pp_mode)} Unknown Date"
            else:
                end = _split_end_of_month(start)
                fname = f"{fbase}_{start.strftime('%Y-%m')}.bplist"
                title = f"{_playlist_title(cfg, pp_mode=pp_mode)} {start.strftime('%Y-%m-%d')} to {end.strftime('%Y-%m-%d')}"
            bplist = _make_bplist(title, month_groups[start], _img)
            (folder_path / fname).write_text(
                json.dumps(bplist, ensure_ascii=False, indent=2), encoding="utf-8"
            )
            saved.append(fname)
    else:  # "single"
        fname = f"{fbase}.bplist"
        _sort_dir = _sort_dir_from_mode(cfg.sort_mode)
        if cfg.source in ("rl", "acc"):
            _rl_cats = [c for c, f in [("true", cfg.cat_true), ("standard", cfg.cat_standard), ("tech", cfg.cat_tech)] if f]
            _rl_ct = _rl_cats[0] if len(_rl_cats) == 1 else "default"
            _img = covers.get(f"acc_single:{cfg.source}:{_rl_ct}:{_sort_dir}", "")
        else:
            _img = covers.get(f"default:{_sort_dir}:{cfg.source}", "")
        bplist = _make_bplist(_playlist_title(cfg, pp_mode=pp_mode), maps, _img)
        (folder_path / fname).write_text(
            json.dumps(bplist, ensure_ascii=False, indent=2), encoding="utf-8"
        )
        saved.append(fname)


def _run_export_configs(
    sigs: "_LoadSignals",
    steam_id: Optional[str],
    configs: "List[_BatchConfig]",
    folder_path: Path,
    covers: Dict[str, str],
) -> None:
    """バッチ設定リストを使って最新データをロードしてエクスポートする（スレッド実行）。
    完了時: sigs.finished.emit([saved_files, errors])
    """
    try:
        saved_files, errors = export_playlist_configs(
            steam_id,
            configs,
            folder_path,
            progress=lambda done, total, label: sigs.progress.emit(done, total, label),
            covers=covers,
        )
        sigs.finished.emit([saved_files, errors])
    except Exception as top_exc:
        sigs.error.emit(str(top_exc))


# ──────────────────────────────────────────────────────────────────────────────
# PlaylistWindow
# ──────────────────────────────────────────────────────────────────────────────

# テーブル列インデックス
_COL_STATUS = 0
_COL_COVER = 1
_COL_SONG = 2
_COL_MEMO = 3
_COL_ONECLICK = 4
_COL_DELETE = 5
_COL_SOURCE_DATE = 6
_COL_DURATION = 7
_COL_DIFF = 8
_COL_MODE = 9
_COL_SS_PLAYED = 10
_COL_SS_RANK = 11
_COL_SS_STARS = 12
_COL_SS_ACC = 13
_COL_SS_PP = 14
_COL_BL_PLAYED = 15
_COL_BL_RANK = 16
_COL_BL_STARS = 17
_COL_BL_ACC = 18
_COL_BL_PP = 19
_COL_BL_WATCHED = 20
_COL_ACC_PLAYED = 21
_COL_ACC_CAT = 22
_COL_ACC_COMPLEXITY = 23
_COL_ACC_ACC = 24
_COL_ACC_AP = 25
_COL_ACC_RANK = 26
_COL_RL_PLAYED = 27
_COL_RL_CAT = 28
_COL_RL_COMPLEXITY = 29
_COL_RL_ACC = 30
_COL_RL_AP = 31
_COL_RL_RANK = 32
_COL_BS_RATE = 33
_COL_BS_UPVOTES = 34
_COL_BS_DOWNVOTES = 35
_COL_FC = 36
_COL_MOD = 37
_COL_MAPPER = 38
_COL_AUTHOR = 39
_COL_BL_MAPPER_PLAYED = 40
_COL_BL_MAPS_PLAYED = 41
_COL_BL_MAPS_WATCHED = 42
_STATS_START = 43
_SCORE_SERVICES = {"scoresaber": "SS", "beatleader": "BL", "accsaber_reloaded": "AccSaber"}
_MISS_HEADER = "Miss"
_STATS_COLUMNS = [(name, "misses", f"{name} Miss", f"{name} ミス数") for name in _SCORE_SERVICES.values()]
_STATS_END = _STATS_START + len(_STATS_COLUMNS)
_METRIC_COLUMNS = {key: _STATS_END + i for i, key in enumerate(("njs", "nps", "bpm"))}
_OLD_COLUMN_COUNT = _STATS_END + len(_METRIC_COLUMNS)
# 旧統合 FC の番号は AccSaber 単独表示に残し、SS と BL は別々に保存する。
_FC_COLUMNS = {"scoresaber": _OLD_COLUMN_COUNT, "beatleader": _OLD_COLUMN_COUNT + 1, "accsaber_reloaded": _COL_FC}
_COL_COUNT = _OLD_COLUMN_COUNT + 2
_FC_SORT_SERVICES = {"ss_fc": "scoresaber", "bl_fc": "beatleader", "rl_fc": "accsaber_reloaded"}
# Batch の取得元ごとの、Status・FC・Mods に使うサービス（画面の _column_service と同じ）。bs は特定のサービスに限らない
_SOURCE_SCORE_SERVICES = {"ss": "scoresaber", "bl": "beatleader", "rl": "accsaber_reloaded", "acc": "accsaber_reloaded"}
# sort_mode の _desc / _asc より前の部分と列の対応
_EXTRA_SORT_COLUMNS = {
    **_METRIC_COLUMNS,
    **{key: _FC_COLUMNS[svc] for key, svc in _FC_SORT_SERVICES.items()},
    "ss_miss": _STATS_START, "bl_miss": _STATS_START + 1, "rl_miss": _STATS_START + 2,
    "mods": _COL_MOD, "dl": _COL_ONECLICK, "del": _COL_DELETE,
}
_MISS_SORT_COLUMNS = {
    f"{prefix}_{direction}": col for prefix, col in _EXTRA_SORT_COLUMNS.items() if _STATS_START <= col < _STATS_END
    for direction in ("desc", "asc")
}
# ★の増減の列。時期を選んだときだけ表示する。列の表示・列幅の保存の対象ではないため、_COL_COUNT に含めない
_STAR_DELTA_COL = _COL_COUNT
_STAR_DELTA_HEADER = "★±"
# 一覧と表示項目で同じ順を使用する。Played と 👀 は画面ごとに片方だけ表示する。
# Mods は表示項目では基本に入れるが、一覧では BeatSaver と ScoreSaber の間に置く。
_GENERAL_COLUMNS = (_COL_STATUS, _COL_COVER, _COL_SONG, _COL_MEMO, _COL_ONECLICK, _COL_DELETE,
                    _COL_SOURCE_DATE, _COL_DURATION, _COL_DIFF, _COL_MODE)
_BS_COLUMNS = (_COL_BS_RATE, _COL_BS_UPVOTES, _COL_BS_DOWNVOTES, _COL_MAPPER, _COL_AUTHOR)
_SS_COLUMNS = (_COL_SS_STARS, _COL_SS_PLAYED, _COL_SS_RANK, _COL_SS_ACC, _COL_SS_PP,
               _FC_COLUMNS["scoresaber"], _STATS_START)
_BL_COLUMNS = (_COL_BL_STARS, _COL_BL_PLAYED, _COL_BL_MAPS_PLAYED, _COL_BL_RANK, _COL_BL_ACC, _COL_BL_PP,
               _FC_COLUMNS["beatleader"], _STATS_START + 1, _COL_BL_MAPPER_PLAYED, _COL_BL_WATCHED, _COL_BL_MAPS_WATCHED)
_RL_COLUMNS = (_COL_RL_CAT, _COL_RL_COMPLEXITY, _COL_RL_PLAYED, _COL_RL_RANK, _COL_RL_ACC, _COL_RL_AP,
               _FC_COLUMNS["accsaber_reloaded"], _STATS_START + 2)
_DEFAULT_COLUMN_ORDER = (
    *_GENERAL_COLUMNS, *_BS_COLUMNS, _COL_MOD, *_SS_COLUMNS, *_BL_COLUMNS, *_RL_COLUMNS,
    *_METRIC_COLUMNS.values(), *range(_COL_ACC_PLAYED, _COL_ACC_RANK + 1),
)
# 「その他」があったときの既定順。このまま保存されている並びは、今の既定順に置き換える。
_OLD_DEFAULT_COLUMN_ORDER = (
    0, 1, 2, 3, 6, 7, 8, 9, 33, 34, 35, 38, 39, 12, 10, 11, 13, 14, 49, 43,
    17, 15, 41, 16, 18, 19, 50, 44, 40, 20, 42, 28, 29, 27, 32, 30, 31, 45, 46, 47, 48,
    4, 5, 36, 37, 21, 22, 23, 24, 25, 26,
)
_OLD_COLUMN_MAP = {
    45: _COL_SS_ACC, 46: _FC_COLUMNS["scoresaber"], 47: _STATS_START,
    50: _COL_BL_ACC, 51: _FC_COLUMNS["beatleader"], 52: _STATS_START + 1,
    **dict(zip(range(_COL_ACC_PLAYED, _COL_ACC_RANK + 1), range(_COL_RL_PLAYED, _COL_RL_RANK + 1))),
}
_REV2_COLUMN_MAP = {44: _STATS_START, 46: _STATS_START + 1}


def _score_status(e: MapEntry, service: str):
    cleared, nf, mods = e.cleared, e.nf_clear, e.player_mods
    if service == "accsaber_reloaded":
        cleared, nf, mods = bool(e.rl_ap_value or e.acc_rl_ap or e.rl_played_at_ts), False, ""
    elif service and service != e.source:
        stats = e.ss_stats if service == "scoresaber" else e.bl_stats
        mods = (stats or {}).get("mods", "")
        played = bool((stats or {}).get("best"))
        cleared = played and classify_play(mods) == "clear"
        nf = played and not cleared
    return cleared, nf, mods


def _mods_text(e: MapEntry, service: str) -> str:
    """Mods 列に表示する文字列を返す。"""
    if not service:
        return e.player_mods
    detail = {"scoresaber": e.ss_stats, "beatleader": e.bl_stats, "accsaber_reloaded": e.rl_stats}[service] or {}
    # AccSaber の player_mods は SS / BL の記録から取った値のため、代わりに使わない
    fallback = e.player_mods if e.source == service and service != "accsaber_reloaded" else ""
    return detail.get("mods", fallback)


def _metric_value(entry, field):
    if not entry.song_hash or (field != "bpm" and not (entry.memo_chart_known and entry.mode and entry.difficulty)):
        return None
    return _metric(getattr(entry, field))


def _stats_value(e: MapEntry, col: int, default=None):
    """_STATS_COLUMNS の列（Miss）の値を返す。"""
    name, key, _, _ = _STATS_COLUMNS[col - _STATS_START]
    value = ({"SS": e.ss_stats, "BL": e.bl_stats, "AccSaber": e.rl_stats}[name] or {}).get(key)
    return default if value is None else value


def _fc_text(entry, service=""):
    if service:
        stats = {"scoresaber": entry.ss_stats, "beatleader": entry.bl_stats,
                 "accsaber_reloaded": entry.rl_stats}[service]
        fc = (stats or {}).get("fc")
        if fc is None and entry.source == service and service != "accsaber_reloaded":
            fc = entry.full_combo
        return "FC" if fc else ""
    ss = (entry.ss_stats or {}).get("fc")
    bl = (entry.bl_stats or {}).get("fc")
    if ss is None and entry.source == "scoresaber":
        ss = entry.full_combo
    if bl is None and entry.source == "beatleader":
        bl = entry.full_combo
    if ss and bl:
        return "FC"
    return "SS" if ss else "BL" if bl else ""



#: 一覧を表示してから、各サービスの列の読み込みを始めるまでの時間
_COLUMNS_START_DELAY_MS = 50
#: 1 回に描く行数。描く間は画面の操作を受け付けないため、少しずつ描く
_RENDER_CHUNK_ROWS = 120

# Memo / DL / Del 列の既定幅
_BUTTON_COLUMN_WIDTH = 46
# 列幅の保存値の版。版の無い保存値の Memo 列は、以前の既定幅（60）のままなら今の既定幅に直す
_COLUMN_WIDTHS_REV = 3
_OLD_MEMO_COLUMN_WIDTH = 60

_COL_LABELS = [
    "Status", "Cover", "Song", "Memo", "DL", "Del", "Date", "Length", "Diff", "Mode",
    "Played", "Rank", "★", "Acc %", "PP",
    "Played", "Rank", "★", "Acc %", "PP", "Watched",
    "Played", "Category", "Cmplx", "Acc %", "AP", "Rank",
    "Played", "Category", "Cmplx", "Acc %", "AP", "Rank",
    "Rating", "⇧", "⇩", "FC", "Mods", "Mapper", "Author", "MP", "Played", "Watched",
    *(label for _, _, label, _ in _STATS_COLUMNS),
    *(key.upper() for key in _METRIC_COLUMNS), "FC", "FC",
]


class _PresetListWidget(QListWidget):
    """行テキストクリックでもチェックボックスをトグルできる QListWidget。"""

    def mouseReleaseEvent(self, event) -> None:  # type: ignore[override]
        item = self.itemAt(event.pos())
        if item is not None and event.button() == Qt.MouseButton.LeftButton:
            before = item.checkState()
            super().mouseReleaseEvent(event)
            # Qt が (already-selected 等の理由で) トグルしなかった場合は手動トグル
            if item.checkState() == before:
                new = (
                    Qt.CheckState.Unchecked
                    if before == Qt.CheckState.Checked
                    else Qt.CheckState.Checked
                )
                item.setCheckState(new)
        else:
            super().mouseReleaseEvent(event)


class _PreviewSelectionChanged(Exception):
    """プレビューの取得を待っている間に、別の曲が選ばれた。"""


_MEMO_ICON_CACHE: Dict[Tuple[bool, bool, bool], QIcon] = {}
_UPDATE_DOWNLOAD_ICON: Optional[QIcon] = None


def _update_download_icon() -> QIcon:
    """更新ありの DL アイコン。通常の DL（緑の丸に下矢印）と見分けられるよう、
    橙の丸に、回る矢印（更新）と下矢印を描く。ライト・ダークのどちらの背景でも縁取りで見える。"""
    global _UPDATE_DOWNLOAD_ICON
    if _UPDATE_DOWNLOAD_ICON is not None:
        return _UPDATE_DOWNLOAD_ICON
    pixmap = QPixmap(128, 128)
    pixmap.fill(Qt.GlobalColor.transparent)
    painter = QPainter(pixmap)
    painter.setRenderHint(QPainter.RenderHint.Antialiasing)
    painter.setPen(QPen(QColor("#8A3A00"), 8))
    painter.setBrush(QColor("#F08A24"))
    painter.drawEllipse(QRectF(6, 6, 116, 116))
    white = QColor("#FFFFFF")
    # 回る矢印：右上から時計回りに 300 度の弧と、その先端の矢じり
    painter.setPen(QPen(white, 9, Qt.PenStyle.SolidLine, Qt.PenCapStyle.RoundCap))
    painter.setBrush(Qt.BrushStyle.NoBrush)
    painter.drawArc(QRectF(26, 26, 76, 76), 60 * 16, -300 * 16)
    painter.setPen(Qt.PenStyle.NoPen)
    painter.setBrush(white)
    painter.drawPolygon(QPolygonF([QPointF(70, 14), QPointF(92, 34), QPointF(64, 44)]))
    # 中央の下矢印
    painter.setPen(QPen(white, 9, Qt.PenStyle.SolidLine, Qt.PenCapStyle.RoundCap, Qt.PenJoinStyle.RoundJoin))
    painter.drawLine(QPointF(64, 46), QPointF(64, 78))
    painter.setBrush(Qt.BrushStyle.NoBrush)
    painter.drawPolyline(QPolygonF([QPointF(52, 68), QPointF(64, 81), QPointF(76, 68)]))
    painter.end()
    _UPDATE_DOWNLOAD_ICON = QIcon(pixmap)
    return _UPDATE_DOWNLOAD_ICON


def _memo_icon(has_memo: bool, dark: bool, reweighted: bool = False, trend: int = 0) -> QIcon:
    """鉛筆アイコンを描く。メモがあれば色付き、無ければ薄い輪郭だけにする。

    reweighted は左上の★、trend は右下の矢印（1：上向きの赤、-1：下向きの青、0：なし）。
    """
    key = (has_memo, dark, reweighted, trend)
    icon = _MEMO_ICON_CACHE.get(key)
    if icon is not None:
        return icon
    pixmap = QPixmap(96, 96)
    pixmap.fill(Qt.GlobalColor.transparent)
    painter = QPainter(pixmap)
    painter.setRenderHint(QPainter.RenderHint.Antialiasing)
    # 先端が左の横向きの鉛筆を描き、先端が左下を向くように回す
    painter.translate(48, 48)
    painter.rotate(-45)
    if has_memo:
        body, wood, eraser = QColor("#FFC83D"), QColor("#FFE7B8"), QColor("#E0607E")
        line = QColor("#FFF3D0") if dark else QColor("#5A3A00")
        lead = QColor("#FFFFFF") if dark else QColor("#2B1B00")
    else:
        body = wood = eraser = QColor(0, 0, 0, 0)
        line = QColor(255, 255, 255, 80) if dark else QColor(0, 0, 0, 75)
        lead = line
    painter.setPen(QPen(line, 5, Qt.PenStyle.SolidLine, Qt.PenCapStyle.RoundCap, Qt.PenJoinStyle.RoundJoin))
    painter.setBrush(wood)
    painter.drawPolygon(QPolygonF([QPointF(-42, 0), QPointF(-22, -11), QPointF(-22, 11)]))
    painter.setBrush(body)
    painter.drawRect(QRectF(-22, -11, 46, 22))
    painter.setBrush(eraser)
    painter.drawRect(QRectF(24, -11, 14, 22))
    painter.setBrush(lead)
    painter.setPen(Qt.PenStyle.NoPen)
    painter.drawPolygon(QPolygonF([QPointF(-43, 0), QPointF(-33, -6), QPointF(-33, 6)]))
    if reweighted:
        # 鉛筆の左上の余白に描画し、列幅・ボタン幅は維持する。
        painter.resetTransform()
        painter.setPen(QPen(QColor("#593700"), 4, Qt.PenStyle.SolidLine,
                            Qt.PenCapStyle.RoundCap, Qt.PenJoinStyle.RoundJoin))
        painter.setBrush(QColor("#FFDA38" if dark else "#FFB400"))
        painter.drawPolygon(QPolygonF([QPointF(x, y) for x, y in (
            (22, 4), (28, 16), (40, 18), (31, 28), (34, 41),
            (22, 35), (10, 41), (13, 28), (4, 18), (16, 16),
        )]))
    if trend:
        # 鉛筆の右下の余白に、軸のある線の矢印を描く。
        painter.resetTransform()
        if trend > 0:
            color = "#FF4D55" if dark else "#DC2338"
            tip, tail, barb = 58, 90, 73
        else:
            color = "#2F9BFF" if dark else "#0A6CD8"
            tip, tail, barb = 90, 58, 75
        painter.setPen(QPen(QColor(color), 9, Qt.PenStyle.SolidLine,
                            Qt.PenCapStyle.RoundCap, Qt.PenJoinStyle.RoundJoin))
        painter.setBrush(Qt.BrushStyle.NoBrush)
        painter.drawLine(QPointF(75, tail), QPointF(75, tip))
        painter.drawPolyline(QPolygonF([QPointF(60, barb), QPointF(75, tip), QPointF(90, barb)]))
    painter.end()
    icon = QIcon(pixmap)
    _MEMO_ICON_CACHE[key] = icon
    return icon


_MEMO_SEARCH_TOOLTIP = (
    "Filter the loaded list by memo text. Separate keywords with spaces to match all of them.",
    "読み込み後の一覧をメモの本文で絞り込みます。スペースで区切ると、複数のキーワードで AND 検索ができます",
)
_HEADER_TOOLTIP_JA = {
    "Published": "公開日",
    "Ranked": "Ranked になった日",
    "Date": "日付",
    "Played": "プレイ日時",
    "Rank": "順位",
    "Category": "カテゴリ",
    "Cmplx": "マップの複雑さ (Complexity)",
    "Acc %": "精度 (%)",
}


def _plain_tooltip(text: str) -> str:
    """本文をリッチテキストとして解釈させず、改行を保って出すツールチップにする。"""
    return f'<div style="white-space: pre-wrap;">{html.escape(text)}</div>'


def _memo_message(
    parent: QWidget,
    icon: QMessageBox.Icon,
    text: str,
    buttons: QMessageBox.StandardButton = QMessageBox.StandardButton.Ok,
) -> QMessageBox.StandardButton:
    box = QMessageBox(icon, ui_text("Memo", "メモ"), text, buttons, parent)
    box.setTextFormat(Qt.TextFormat.PlainText)
    if buttons & QMessageBox.StandardButton.No:
        box.setDefaultButton(QMessageBox.StandardButton.No)
        box.button(QMessageBox.StandardButton.No).setText(ui_text("No", "いいえ"))
        box.button(QMessageBox.StandardButton.Yes).setText(ui_text("Yes", "はい"))
    result = QMessageBox.StandardButton(box.exec())
    box.deleteLater()
    return result


class _MemoButton(QPushButton):
    """一覧の鉛筆ボタン。行の entry と、反映済みの表示内容を持つ。"""

    def __init__(self, entry: MapEntry) -> None:
        super().__init__("")
        self.entry = entry
        self.view: Optional[Tuple[bool, bool, Tuple[str, str], bool, bool, bool, str]] = None


class _MemoEditDialog(QDialog):
    """1曲分のメモを編集するダイアログ。"""

    def __init__(
        self,
        memo_dir: Path,
        info: map_memo.SongInfo,
        state: map_memo.MemoState,
        parent: Optional[QWidget] = None,
    ) -> None:
        super().__init__(parent)
        self._memo_dir = memo_dir
        self._info = info
        self._opened = state
        set_window_title(self, "Memo", "メモ")
        layout = QVBoxLayout(self)
        for text, bold in ((info.song_name, True), (f"Mapper: {info.level_author}", False)):
            label = QLabel(text)
            label.setTextFormat(Qt.TextFormat.PlainText)
            label.setWordWrap(True)
            if bold:
                font = label.font()
                font.setBold(True)
                label.setFont(font)
            layout.addWidget(label)
        self._memo = MemoEditor(state.text, memo_dir)
        self._editor = self._memo.input
        self._warning = self._memo.warning
        layout.addWidget(self._memo, 1)
        hint = make_label("Saving an empty memo deletes it.", "メモを空にして保存すると削除されます。")
        hint.setWordWrap(True)
        layout.addWidget(hint)
        buttons = QDialogButtonBox(
            QDialogButtonBox.StandardButton.Save | QDialogButtonBox.StandardButton.Cancel
        )
        localize_button_box(buttons)
        buttons.accepted.connect(self._save)
        buttons.rejected.connect(self.reject)
        layout.addWidget(buttons)
        # メモ入力欄が MapMemo と同じ行数になるよう、余った高さを空けない
        self.resize(680, self.minimumSizeHint().height())
        self._editor.setFocus()

    def can_edit_safely(self) -> bool:
        return self._memo.safe

    def _save(self) -> None:
        """保存する。外での変更は確認し、失敗したら入力を残したまま理由を出す。"""
        text = self._memo.source
        deleting = map_memo.is_blank(text)
        accepted: Optional[map_memo.MemoState] = None
        while True:
            try:
                map_memo.save_memo(self._memo_dir, self._info, self._opened, text, accepted)
                break
            except map_memo.MemoConflict as conflict:
                action = ui_text("Delete it?", "削除しますか？") if deleting else ui_text(
                    "Overwrite it with your text?", "編集中の内容で上書きしますか？"
                )
                message = {
                    map_memo.CONFLICT_UPDATED: ui_text(
                        f"This memo was changed outside this window.\n{action}", f"ほかの画面でメモが変更されました。\n{action}",
                    ),
                    map_memo.CONFLICT_CREATED: ui_text(
                        f"A memo was created outside this window.\n{action}", f"ほかの画面でメモが作成されました。\n{action}",
                    ),
                    map_memo.CONFLICT_DELETED: ui_text(
                        "This memo was deleted outside this window.\nCreate it again?",
                        "ほかの画面でメモが削除されました。\nメモを再作成しますか？",
                    ),
                }[conflict.kind]
                if conflict.current.text:
                    message += ui_text("\n\nCurrent memo:\n", "\n\n現在のメモ\n") + conflict.current.text
                answer = _memo_message(
                    self, QMessageBox.Icon.Question, message,
                    QMessageBox.StandardButton.Yes | QMessageBox.StandardButton.No,
                )
                if answer != QMessageBox.StandardButton.Yes:
                    return
                accepted = conflict.current
            except (map_memo.MemoBlocked, OSError, ValueError) as exc:
                _memo_message(self, QMessageBox.Icon.Warning, ui_text("The memo was not saved.", "メモを保存できませんでした。") + f"\n{exc}")
                return
        self.accept()


class PlaylistWindow(QMainWindow):
    """Playlist 画面デモ。"""

    settings_requested = Signal()

    def __init__(
        self,
        steam_id: Optional[str] = None,
        initial_source_tab: str = "snapshot",
        parent: Optional[QWidget] = None,
    ) -> None:
        super().__init__(parent)
        set_window_title(self, *PLAYLIST_WINDOW_TITLE)
        self.resize(*self._DEFAULT_WINDOW_SIZE)
        self._initialize_window_state(steam_id, initial_source_tab)
        root = self._build_base_layout()

        self._build_source_group(root)

        self._build_filter_group(root)

        self._build_export_group(root)

        # ─ テーブル ─────────────────────────────────────────────────
        self._table_stack = QStackedWidget(self)
        self._default_numeric_delegate = _NoEditItemDelegate(self)
        self._transparent_selection_delegate = _TransparentSelectionItemDelegate(self)
        self._maps_rate_delegate = _PercentageBarDelegate(self, max_value=100.0, gradient_min=0.0)
        self._visible_columns = {}
        self._column_orders = {}
        self._snapshot_table = self._create_playlist_table()
        self._maps_table = self._create_playlist_table()
        # 既定の列幅を適用（保存済み state があれば後で上書きされる）
        self._apply_default_column_widths()
        self._table_stack.addWidget(self._snapshot_table)
        self._table_stack.addWidget(self._maps_table)
        self._table = self._snapshot_table
        self._apply_row_height(refresh_table=False)

        root.addWidget(self._table_stack, 1)

        self._selection_status_row = QWidget()
        self._selection_status_row.setStyleSheet("background: transparent;")
        _selection_status_layout = QHBoxLayout(self._selection_status_row)
        _selection_status_layout.setContentsMargins(4, 0, 0, 0)
        _selection_status_layout.setSpacing(0)
        self._selection_status_label = make_label("0 rows selected", "0 行を選択中")
        self._selection_status_label.setAlignment(Qt.AlignmentFlag.AlignLeft | Qt.AlignmentFlag.AlignVCenter)
        self._selection_status_label.setMinimumHeight(18)
        _selection_status_layout.addWidget(self._selection_status_label)
        self._btn_download_selected = QPushButton("")
        self._btn_download_selected.setIcon(QIcon(str(RESOURCES_DIR / "onclick_download.png")))
        self._btn_download_selected.setIconSize(QSize(18, 18))
        self._btn_download_selected.setFixedWidth(34)
        set_tooltip(self._btn_download_selected, "Download the selected maps", "選択中のマップをまとめてダウンロードします")
        self._btn_download_selected.setEnabled(False)
        self._btn_download_selected.clicked.connect(self._download_selected_entries)
        self._register_secondary_buttons(self._btn_download_selected)
        _selection_status_layout.addSpacing(8)
        _selection_status_layout.addWidget(self._btn_download_selected)
        self._beatsaver_cache_status_label = make_label("BeatSaver cache: idle", "BeatSaver キャッシュ: 待機中")
        self._beatsaver_cache_status_label.setAlignment(Qt.AlignmentFlag.AlignLeft | Qt.AlignmentFlag.AlignVCenter)
        self._beatsaver_cache_status_label.setMinimumHeight(18)
        self._beatsaver_cache_status_label.setStyleSheet("color: #aaa;")
        _selection_status_layout.addSpacing(12)
        _selection_status_layout.addWidget(self._beatsaver_cache_status_label)
        self._bl_mapper_cache_status_label = make_label("Mapper cache: idle", "Mapper キャッシュ: 待機中")
        self._bl_mapper_cache_status_label.setAlignment(Qt.AlignmentFlag.AlignLeft | Qt.AlignmentFlag.AlignVCenter)
        self._bl_mapper_cache_status_label.setMinimumHeight(18)
        self._bl_mapper_cache_status_label.setStyleSheet("color: #aaa;")
        _selection_status_layout.addSpacing(12)
        _selection_status_layout.addWidget(self._bl_mapper_cache_status_label)
        self._btn_mapper_top = QPushButton("Mapper List")
        set_tooltip(
            self._btn_mapper_top,
            "Show BeatLeader mapper counts from cached data",
            "キャッシュ済みの BeatLeader データから Mapper ごとの件数を表示します",
        )
        self._btn_mapper_top.clicked.connect(self._on_mapper_top_clicked)
        self._register_secondary_buttons(self._btn_mapper_top)
        _selection_status_layout.addSpacing(8)
        _selection_status_layout.addWidget(self._btn_mapper_top)
        self._columns_status_label = make_label("Loading service columns...", "各サービスの列を読み込み中...")
        self._columns_status_label.setMinimumHeight(18)
        self._columns_status_label.setStyleSheet("color: #aaa;")
        self._columns_status_label.setVisible(False)
        _selection_status_layout.addSpacing(12)
        _selection_status_layout.addWidget(self._columns_status_label)
        _selection_status_layout.addStretch()
        self._btn_columns = QPushButton()
        set_text(self._btn_columns, "Columns", "表示項目")
        self._btn_columns.clicked.connect(self._choose_columns)
        _selection_status_layout.addWidget(self._btn_columns)
        _selection_status_layout.addSpacing(8)

        # ステータスバー埋め込み型の進捗表示（Search 等をモーダルにせず操作可能にする）。
        self._inline_progress_label = QLabel("")
        self._inline_progress_label.setStyleSheet("color: #aaa;")
        self._inline_progress_label.setAlignment(Qt.AlignmentFlag.AlignRight | Qt.AlignmentFlag.AlignVCenter)
        self._inline_progress_label.setVisible(False)
        self._inline_progress_bar = QProgressBar()
        self._inline_progress_bar.setFixedWidth(120)
        self._inline_progress_bar.setFixedHeight(16)
        self._inline_progress_bar.setTextVisible(False)
        self._inline_progress_bar.setVisible(False)
        self._inline_progress_cancel = QPushButton("✖")
        set_tooltip(self._inline_progress_cancel, "Cancel loading", "読み込みをキャンセルします")
        self._inline_progress_cancel.setFixedSize(20, 20)
        # 共通の secondary スタイルに上書きされないよう、登録せず専用スタイルを当てる。
        self._inline_progress_cancel.setStyleSheet(
            "QPushButton {"
            " padding: 0px; font-weight: bold; color: #ffffff;"
            " background-color: #c0392b; border: none; border-radius: 3px;"
            " }"
            "QPushButton:hover { background-color: #e74c3c; }"
        )
        self._inline_progress_cancel.setVisible(False)
        self._inline_progress_cancel.clicked.connect(self._cancel_inline_load)
        self._inline_progress_active = False
        _selection_status_layout.addWidget(self._inline_progress_label)
        _selection_status_layout.addSpacing(6)
        _selection_status_layout.addWidget(self._inline_progress_bar)
        _selection_status_layout.addSpacing(4)
        _selection_status_layout.addWidget(self._inline_progress_cancel)
        _selection_status_layout.addSpacing(10)

        self._btn_row_height_up = QPushButton("▲")
        set_tooltip(self._btn_row_height_up, "Increase row height", "行の高さを大きくします")
        self._btn_row_height_up.setFixedWidth(28)
        self._btn_row_height_up.clicked.connect(self._on_row_height_up)
        self._btn_row_height_dn = QPushButton("▼")
        set_tooltip(self._btn_row_height_dn, "Decrease row height", "行の高さを小さくします")
        self._btn_row_height_dn.setFixedWidth(28)
        self._btn_row_height_dn.clicked.connect(self._on_row_height_dn)

        self._btn_scroll_top = QPushButton("↑")
        set_tooltip(self._btn_scroll_top, "Scroll to the top", "一覧の先頭までスクロールします")
        self._btn_scroll_top.clicked.connect(self._scroll_table_to_top)
        self._btn_scroll_bottom = QPushButton("↓")
        set_tooltip(self._btn_scroll_bottom, "Scroll to the bottom", "一覧の末尾までスクロールします")
        self._btn_scroll_bottom.clicked.connect(self._scroll_table_to_bottom)
        self._register_secondary_buttons(
            self._btn_row_height_up,
            self._btn_row_height_dn,
            self._btn_scroll_top,
            self._btn_scroll_bottom,
        )
        # 一覧の下の段のボタンは、押してもフォーカスを取らない（取ると Enter / Delete が一覧に効かなくなる）
        for _b in (
            self._btn_download_selected, self._btn_mapper_top, self._inline_progress_cancel,
            self._btn_row_height_up, self._btn_row_height_dn, self._btn_scroll_top, self._btn_scroll_bottom,
        ):
            _b.setFocusPolicy(Qt.FocusPolicy.NoFocus)
        self._btn_row_height_up.setFixedHeight(20)
        self._btn_row_height_dn.setFixedHeight(20)
        self._btn_scroll_top.setFixedHeight(20)
        self._btn_scroll_bottom.setFixedHeight(20)
        self._btn_row_height_up.setStyleSheet("QPushButton { padding: 0px; }")
        self._btn_row_height_dn.setStyleSheet("QPushButton { padding: 0px; }")
        self._btn_scroll_top.setFixedWidth(28)
        self._btn_scroll_bottom.setFixedWidth(28)
        self._btn_scroll_top.setStyleSheet("QPushButton { padding: 0px; }")
        self._btn_scroll_bottom.setStyleSheet("QPushButton { padding: 0px; }")
        _selection_status_layout.addWidget(self._btn_row_height_up)
        _selection_status_layout.addSpacing(4)
        _selection_status_layout.addWidget(self._btn_row_height_dn)
        _selection_status_layout.addSpacing(8)
        _selection_status_layout.addWidget(self._btn_scroll_top)
        _selection_status_layout.addSpacing(4)
        _selection_status_layout.addWidget(self._btn_scroll_bottom)
        root.addWidget(self._selection_status_row, 0)

        self.statusBar().hide()
        self._update_selection_status()
        self._update_bl_mapper_cache_status()

        # 一覧テーブルは NoFocus のため、↑↓等での行移動をアプリ全体の
        # イベントフィルタで拾う（初回表示直後などフォーカスが乗っていない
        # 状態でもキー操作を効かせるため、keyPressEvent 依存にしない）。
        app = QApplication.instance()
        if app is not None:
            app.installEventFilter(self)

        # ─ Right panel: Batch Export ────────────────────────────────────
        _right_w = QWidget()
        _right_w.setMinimumWidth(180)
        _rl = QVBoxLayout(_right_w)
        _rl.setSpacing(4)
        _rl.setContentsMargins(4, 4, 4, 4)
        self.__cols.addWidget(_right_w)

        # 右パネル内を縦スプリッタで分割 (上: Preview / 中: Batch Queue / 下: Quick Presets)
        self._right_splitter = QSplitter(Qt.Orientation.Vertical)
        self._right_splitter.setChildrenCollapsible(False)
        _rl.addWidget(self._right_splitter)

        self._preview_pane = QWidget()
        self._preview_pane.setObjectName("previewPane")
        _preview_layout = QVBoxLayout(self._preview_pane)
        _preview_layout.setSpacing(6)
        _preview_layout.setContentsMargins(6, 6, 6, 6)
        self._right_splitter.addWidget(self._preview_pane)

        self._preview_title_widget = QWidget()
        _preview_title_row = QHBoxLayout(self._preview_title_widget)
        _preview_title_row.setSpacing(6)
        _preview_title_row.setContentsMargins(0, 0, 0, 0)
        _preview_layout.addWidget(self._preview_title_widget, 0)

        self._preview_title_label = QLabel(ui_text("No map selected", "マップが選択されていません"))
        self._preview_title_label.setWordWrap(False)
        self._preview_title_label.setStyleSheet("font-weight: 600;")
        _preview_title_row.addWidget(self._preview_title_label, 1)

        self._mtran_settings = mtran.load_mtran_settings()
        self._mtran_toggle = _ToggleSwitch("Ollama" if self._mtran_settings.backend == "Ollama" else "MTran")
        self._mtran_toggle.setChecked(self._mtran_settings.enabled)
        # MTranServer が使えるか（None = まだ分からない）。接続できないと分かったら ToolTip を導入の案内にする
        self._mtran_available: Optional[bool] = None
        self._update_translation_toggle()
        self._mtran_toggle.toggled.connect(self._on_mtran_toggled)
        _preview_title_row.addWidget(self._mtran_toggle, 0)

        self._preview_translate_button = QPushButton()
        set_text(self._preview_translate_button, "Translate", "翻訳")
        self._preview_translate_button.setVisible(True)
        self._preview_translate_button.setEnabled(False)
        set_tooltip(
            self._preview_translate_button,
            "Translate BeatSaver description with Google",
            "BeatSaver のマップの説明を Google で翻訳します",
        )
        self._preview_translate_button.clicked.connect(self._translate_preview_description)
        self._register_secondary_buttons(self._preview_translate_button)
        _preview_title_row.addWidget(self._preview_translate_button, 0)

        self._preview_bsr_button = QPushButton("")
        self._preview_bsr_button.setVisible(False)
        set_tooltip(self._preview_bsr_button, "Copy BSR", "BSR をコピーします")
        self._preview_bsr_button.setProperty("copy_text", "")
        self._preview_bsr_button.clicked.connect(self._copy_preview_bsr)
        self._register_secondary_buttons(self._preview_bsr_button)
        _preview_title_row.addWidget(self._preview_bsr_button, 0)

        _preview_content = QWidget()
        _preview_content_layout = QHBoxLayout(_preview_content)
        _preview_content_layout.setSpacing(6)
        _preview_content_layout.setContentsMargins(0, 0, 0, 0)

        _preview_media_col = QWidget()
        _preview_media_layout = QVBoxLayout(_preview_media_col)
        _preview_media_layout.setSpacing(6)
        _preview_media_layout.setContentsMargins(0, 0, 0, 0)
        _preview_content_layout.addWidget(_preview_media_col, 0)

        self._preview_image = make_label("(no cover)", "（カバーなし）")
        self._preview_image.setAlignment(Qt.AlignmentFlag.AlignCenter)
        self._preview_image.setFixedSize(160, 160)
        # 地はどのテーマでも黒なので、「カバーなし」などの文字も明るい色に固定する
        self._preview_image.setStyleSheet("border: 1px solid #555; background: #1a1a1a; color: #c8c8c8;")
        _preview_media_layout.addWidget(self._preview_image, 0, Qt.AlignmentFlag.AlignTop)

        _preview_link_rows = QVBoxLayout()
        _preview_link_rows.setSpacing(2)
        _preview_link_rows.setContentsMargins(0, 0, 0, 0)
        _preview_media_layout.addLayout(_preview_link_rows)

        # ── 1行目: BeatSaver / OneClickDownload ──
        _preview_link_row1 = QHBoxLayout()
        _preview_link_row1.setSpacing(4)
        _preview_link_row1.setContentsMargins(0, 0, 0, 0)
        _preview_link_rows.addLayout(_preview_link_row1)

        # ── 2行目: BeatLeader / Replay / Global#1 / Local#1 ──
        _preview_link_row2 = QHBoxLayout()
        _preview_link_row2.setSpacing(4)
        _preview_link_row2.setContentsMargins(0, 0, 0, 0)
        _preview_link_rows.addLayout(_preview_link_row2)

        # ── 3行目: リプレイビューア切り替え（BL / Arc） ──
        _preview_link_row3 = QHBoxLayout()
        _preview_link_row3.setSpacing(4)
        _preview_link_row3.setContentsMargins(0, 0, 0, 0)
        _preview_link_rows.addLayout(_preview_link_row3)

        self._preview_text_col = QWidget()
        _preview_text_layout = QVBoxLayout(self._preview_text_col)
        _preview_text_layout.setSpacing(4)
        _preview_text_layout.setContentsMargins(0, 0, 0, 0)
        _preview_content_layout.addWidget(self._preview_text_col, 1)

        self._preview_meta_text = QTextBrowser()
        self._preview_meta_text.setReadOnly(True)
        self._preview_meta_text.setOpenExternalLinks(True)
        self._preview_meta_text.setOpenLinks(True)
        self._preview_meta_text.setContextMenuPolicy(Qt.ContextMenuPolicy.CustomContextMenu)
        self._preview_meta_text.customContextMenuRequested.connect(self._show_preview_meta_context_menu)
        self._preview_meta_text.setHorizontalScrollBarPolicy(Qt.ScrollBarPolicy.ScrollBarAlwaysOff)
        self._preview_meta_text.setMinimumHeight(140)
        self._apply_preview_meta_frame_theme()
        _preview_text_layout.addWidget(self._preview_meta_text, 1)

        self._mtran_status_label = QLabel("")
        self._mtran_status_label.setWordWrap(True)
        self._mtran_status_label.setTextFormat(Qt.TextFormat.PlainText)
        self._mtran_status_label.setVisible(False)
        _preview_text_layout.addWidget(self._mtran_status_label, 0)
        self._mtran_status_buttons = QWidget()
        # 説明の欄が狭いとき（既定の幅など）は、ボタンを縦に並べる（_fit_mtran_status_layout）
        _mtran_button_row = QBoxLayout(QBoxLayout.Direction.LeftToRight, self._mtran_status_buttons)
        _mtran_button_row.setContentsMargins(0, 0, 0, 0)
        _mtran_button_row.setSpacing(4)
        self._btn_mtran_retry = QPushButton()
        set_text(self._btn_mtran_retry, "Retry", "再試行")
        set_tooltip(self._btn_mtran_retry, "Retry translation", "翻訳を再試行します")
        self._btn_mtran_retry.clicked.connect(self._retry_translation_clicked)
        self._btn_mtran_settings = QPushButton()
        set_text(self._btn_mtran_settings, "Settings", "設定")
        set_tooltip(self._btn_mtran_settings, "Open translation settings", "翻訳の設定を開きます")
        self._btn_mtran_settings.clicked.connect(self.settings_requested)
        self._register_secondary_buttons(self._btn_mtran_retry, self._btn_mtran_settings)
        _mtran_button_row.addWidget(self._btn_mtran_retry)
        _mtran_button_row.addWidget(self._btn_mtran_settings)
        _mtran_button_row.addStretch(1)
        self._mtran_status_buttons.setVisible(False)
        _preview_text_layout.addWidget(self._mtran_status_buttons, 0)

        self._btn_preview_open = QPushButton("")
        self._btn_preview_open.setEnabled(False)
        set_tooltip(self._btn_preview_open, "Open on BeatSaver", "BeatSaver で開きます")
        self._btn_preview_open.setIcon(QIcon(str(RESOURCES_DIR / "beatsaver_logo.png")))
        self._btn_preview_open.setIconSize(QSize(18, 18))
        self._btn_preview_open.setFixedWidth(34)
        self._btn_preview_open.clicked.connect(self._open_selected_preview_url)
        self._register_secondary_buttons(self._btn_preview_open)
        _preview_link_row1.addWidget(self._btn_preview_open)

        self._btn_preview_download = QPushButton("")
        self._btn_preview_download.setEnabled(False)
        set_tooltip(self._btn_preview_download, "OneClickDownload", "OneClickDownload でダウンロードします")
        self._btn_preview_download.setIcon(QIcon(str(RESOURCES_DIR / "onclick_download.png")))
        self._btn_preview_download.setIconSize(QSize(18, 18))
        self._btn_preview_download.setFixedWidth(34)
        self._btn_preview_download.clicked.connect(self._download_selected_preview_entry)
        self._register_secondary_buttons(self._btn_preview_download)
        _preview_link_row1.addWidget(self._btn_preview_download)

        # ScoreSaber のリプレイ（自分 / Global #1）。
        self._btn_preview_ss_replay = QPushButton("")
        self._btn_preview_ss_replay.setIcon(QIcon(str(RESOURCES_DIR / "ss_replay_btn.png")))
        self._btn_preview_ss_replay.setIconSize(QSize(18, 18))
        self._btn_preview_ss_replay.setEnabled(False)
        set_tooltip(self._btn_preview_ss_replay, "My Replay on ScoreSaber", "ScoreSaber で自分のリプレイを開きます")
        self._btn_preview_ss_replay.setFixedWidth(34)
        self._btn_preview_ss_replay.clicked.connect(self._open_selected_preview_url)
        self._register_secondary_buttons(self._btn_preview_ss_replay)
        _preview_link_row1.addWidget(self._btn_preview_ss_replay)

        self._btn_preview_ss1_replay = QPushButton("")
        self._btn_preview_ss1_replay.setIcon(QIcon(str(RESOURCES_DIR / "ss_no1_replay_btn.png")))
        self._btn_preview_ss1_replay.setIconSize(QSize(18, 18))
        self._btn_preview_ss1_replay.setEnabled(False)
        set_tooltip(self._btn_preview_ss1_replay, "Global #1 Replay on ScoreSaber", "ScoreSaber で世界1位のリプレイを開きます")
        self._btn_preview_ss1_replay.setFixedWidth(34)
        self._btn_preview_ss1_replay.clicked.connect(self._open_selected_preview_url)
        self._register_secondary_buttons(self._btn_preview_ss1_replay)
        _preview_link_row1.addWidget(self._btn_preview_ss1_replay)

        self._btn_preview_bl = QPushButton("")
        self._btn_preview_bl.setEnabled(False)
        set_tooltip(self._btn_preview_bl, "Open on BeatLeader", "BeatLeader で開きます")
        self._btn_preview_bl.setIcon(QIcon(str(RESOURCES_DIR / "beatleader_logo.webp")))
        self._btn_preview_bl.setIconSize(QSize(18, 18))
        self._btn_preview_bl.setFixedWidth(34)
        self._btn_preview_bl.clicked.connect(self._open_selected_preview_url)
        self._register_secondary_buttons(self._btn_preview_bl)
        _preview_link_row2.addWidget(self._btn_preview_bl)

        self._btn_preview_replay = QPushButton("")
        self._btn_preview_replay.setIcon(QIcon(str(RESOURCES_DIR / "replay_btn.png")))
        self._btn_preview_replay.setIconSize(QSize(18, 18))
        self._btn_preview_replay.setEnabled(False)
        set_tooltip(self._btn_preview_replay, "Open replay", "リプレイを開きます")
        self._btn_preview_replay.setFixedWidth(34)
        self._btn_preview_replay.clicked.connect(self._open_selected_preview_url)
        self._register_secondary_buttons(self._btn_preview_replay)
        _preview_link_row2.addWidget(self._btn_preview_replay)

        self._btn_preview_global1_replay = QPushButton("")
        self._btn_preview_global1_replay.setIcon(QIcon(str(RESOURCES_DIR / "global_no1_replay_btn.png")))
        self._btn_preview_global1_replay.setIconSize(QSize(18, 18))
        self._btn_preview_global1_replay.setEnabled(False)
        set_tooltip(self._btn_preview_global1_replay, "Global #1 Replay on BeatLeader", "BeatLeader で世界1位のリプレイを開きます")
        self._btn_preview_global1_replay.setFixedWidth(34)
        self._btn_preview_global1_replay.clicked.connect(self._open_selected_preview_url)
        self._register_secondary_buttons(self._btn_preview_global1_replay)
        _preview_link_row2.addWidget(self._btn_preview_global1_replay)

        self._btn_preview_local1_replay = QPushButton("")
        self._btn_preview_local1_replay.setIcon(QIcon(str(RESOURCES_DIR / "local_no1_replay_btn.png")))
        self._btn_preview_local1_replay.setIconSize(QSize(18, 18))
        self._btn_preview_local1_replay.setEnabled(False)
        set_tooltip(self._btn_preview_local1_replay, "Local #1 Replay on BeatLeader", "BeatLeader で国内1位のリプレイを開きます")
        self._btn_preview_local1_replay.setFixedWidth(34)
        self._btn_preview_local1_replay.clicked.connect(self._open_selected_preview_url)
        self._register_secondary_buttons(self._btn_preview_local1_replay)
        _preview_link_row2.addWidget(self._btn_preview_local1_replay)

        # リプレイを開くビューアの切り替え（BeatLeader / ArcViewer）。3行目の左に配置。
        self._replay_viewer_group = QButtonGroup(self)
        self._rb_replay_bl = QRadioButton("BL")
        set_tooltip(self._rb_replay_bl, "Open replays in the BeatLeader viewer", "リプレイを BeatLeader のビューアで開きます")
        self._rb_replay_legacy = QRadioButton()
        set_text(self._rb_replay_legacy, "BL(OD)", "BL(旧)")
        set_tooltip(self._rb_replay_legacy, "Open replays in the legacy BeatLeader viewer", "リプレイを BeatLeader の旧ビューアで開きます")
        self._rb_replay_arc = QRadioButton("Arc")
        set_tooltip(self._rb_replay_arc, "Open replays in ArcViewer", "リプレイを ArcViewer で開きます")
        self._replay_buttons = {
            "bl": self._rb_replay_bl,
            "bl_legacy": self._rb_replay_legacy,
            "arc": self._rb_replay_arc,
        }
        for button in self._replay_buttons.values():
            self._replay_viewer_group.addButton(button)
            _preview_link_row3.addWidget(button)
        self._rb_replay_bl.setChecked(True)
        self._replay_viewer_group.buttonToggled.connect(self._on_replay_viewer_changed)
        _preview_link_row3.addStretch(1)

        _preview_media_layout.addStretch(1)
        _preview_layout.addWidget(_preview_content, 1)

        # ScoreSaber のリウェイトの推移（記録がある譜面だけに出る）
        self._preview_reweights = ReweightPanel()
        _preview_layout.addWidget(self._preview_reweights, 0)

        # ── 上ペイン: Batch Export ──
        _top_pane = QWidget()
        _top_layout = QVBoxLayout(_top_pane)
        _top_layout.setSpacing(6)
        _top_layout.setContentsMargins(0, 0, 0, 0)
        self._right_splitter.addWidget(_top_pane)

        _batch_title_row = QHBoxLayout()
        _batch_title = make_label("Batch Export", "Batch 出力")
        _batch_title.setStyleSheet("font-weight: bold; font-size: 13px;")
        _batch_title_row.addWidget(_batch_title)
        _batch_title_row.addStretch()
        self._btn_bq_load = QPushButton()
        set_text(self._btn_bq_load, "⏴ Load", "⏴ 読み込み")
        set_tooltip(
            self._btn_bq_load,
            "Restore Source / Filter / Export Style from the selected entry",
            "選択中の1件から「読み込み元」「読み込んだリストの絞り込み」「出力」の設定を復元します",
        )
        self._btn_bq_load.setEnabled(False)
        self._btn_bq_load.clicked.connect(self._batch_restore_selected)
        self._register_secondary_buttons(self._btn_bq_load)
        _batch_title_row.addWidget(self._btn_bq_load)
        self._btn_preview_cover = QPushButton()
        set_text(self._btn_preview_cover, "🖼️ Playlist Covers", "🖼️ プレイリストのカバー")
        self._register_secondary_buttons(self._btn_preview_cover)
        set_tooltip(
            self._btn_preview_cover,
            "Select an export folder and view the .bplist cover images",
            "出力フォルダを選択し、.bplist のカバー画像を一覧表示します",
        )
        self._btn_preview_cover.clicked.connect(self._show_cover_preview)
        _batch_title_row.addWidget(self._btn_preview_cover)
        _top_layout.addLayout(_batch_title_row)

        self._batch_queue_list = QListWidget()
        self._batch_queue_list.setAlternatingRowColors(True)
        self._batch_queue_list.setWordWrap(True)
        self._batch_queue_list.setSelectionMode(QAbstractItemView.SelectionMode.ExtendedSelection)
        set_tooltip(
            self._batch_queue_list,
            "Export checked entries only (select a row to remove it)",
            "チェックした項目のみを出力します（行を選択すると、「削除」の対象になります）",
        )
        _top_layout.addWidget(self._batch_queue_list, 1)

        _queue_btn_row = QHBoxLayout()
        _btn_bq_all = QPushButton()
        set_text(_btn_bq_all, "All", "全選択")
        set_tooltip(_btn_bq_all, "Enable all entries", "すべての項目を有効にします")
        _btn_bq_all.clicked.connect(lambda: self._batch_set_all_enabled(True))
        _queue_btn_row.addWidget(_btn_bq_all)
        _btn_bq_none = QPushButton()
        set_text(_btn_bq_none, "None", "全解除")
        set_tooltip(_btn_bq_none, "Disable all entries", "すべての項目を無効にします")
        _btn_bq_none.clicked.connect(lambda: self._batch_set_all_enabled(False))
        _queue_btn_row.addWidget(_btn_bq_none)
        self._batch_count_label = make_label("0 items", "0 件")
        _queue_btn_row.addWidget(self._batch_count_label)
        _queue_btn_row.addStretch()
        self._btn_bq_remove = QPushButton()
        set_text(self._btn_bq_remove, "Remove", "削除")
        set_tooltip(self._btn_bq_remove, "Remove the selected row", "選択した行を削除します")
        self._btn_bq_remove.setEnabled(False)
        self._btn_bq_remove.clicked.connect(self._batch_remove_selected)
        _queue_btn_row.addWidget(self._btn_bq_remove)
        _btn_bq_clear = QPushButton()
        set_text(_btn_bq_clear, "Clear", "クリア")
        set_tooltip(_btn_bq_clear, "Remove all entries", "すべての項目を削除します")
        _btn_bq_clear.clicked.connect(self._batch_clear)
        _queue_btn_row.addWidget(_btn_bq_clear)
        self._register_secondary_buttons(_btn_bq_all, _btn_bq_none, self._btn_bq_remove, _btn_bq_clear)
        self._set_nonshrinking_button_width(_btn_bq_all, _btn_bq_none, self._btn_bq_load, self._btn_bq_remove, _btn_bq_clear)
        _top_layout.addLayout(_queue_btn_row)

        _export_all_btn_row = QHBoxLayout()
        self._btn_batch_export_all = QPushButton()
        set_text(self._btn_batch_export_all, "📤 Export All", "📤 すべて出力")
        self._btn_batch_export_all.clicked.connect(self._batch_export_all)
        self._btn_batch_export_all.setFixedHeight(26)
        self._btn_batch_export_all.setStyleSheet(
            "QPushButton { background-color: #1a6b3a; color: white; font-weight: bold; font-size: 12px; border-radius: 4px; }"
            "QPushButton:hover { background-color: #1e8046; }"
            "QPushButton:disabled { background-color: #444; color: #888; }"
        )
        _export_all_btn_row.addWidget(self._btn_batch_export_all)
        _top_layout.addLayout(_export_all_btn_row)

        # ── 下ペイン: Quick Presets ──
        _bot_pane = QWidget()
        _bot_layout = QVBoxLayout(_bot_pane)
        _bot_layout.setSpacing(6)
        _bot_layout.setContentsMargins(0, 0, 0, 0)
        self._right_splitter.addWidget(_bot_pane)

        _bot_layout.addWidget(make_label("Quick Presets:", "クイックプリセット:"))

        self._preset_list_w = _PresetListWidget()
        self._preset_list_w.setAlternatingRowColors(True)
        for _p in _BATCH_PRESETS:
            _pi = QListWidgetItem(_p.label)
            _pi.setFlags(_pi.flags() | Qt.ItemFlag.ItemIsUserCheckable)
            _pi.setCheckState(Qt.CheckState.Unchecked)
            _pi.setData(Qt.ItemDataRole.UserRole, _p)
            self._preset_list_w.addItem(_pi)
        _bot_layout.addWidget(self._preset_list_w, 1)

        _preset_btn_row = QHBoxLayout()
        _btn_pa = QPushButton()
        set_text(_btn_pa, "All", "全選択")
        _btn_pa.clicked.connect(
            lambda: [self._preset_list_w.item(i).setCheckState(Qt.CheckState.Checked)
                     for i in range(self._preset_list_w.count())]
        )
        _btn_pn = QPushButton()
        set_text(_btn_pn, "None", "全解除")
        _btn_pn.clicked.connect(
            lambda: [self._preset_list_w.item(i).setCheckState(Qt.CheckState.Unchecked)
                     for i in range(self._preset_list_w.count())]
        )
        _preset_btn_row.addWidget(_btn_pa)
        _preset_btn_row.addWidget(_btn_pn)
        _preset_btn_row.addStretch()
        self._btn_add_presets = QPushButton()
        set_text(self._btn_add_presets, "➕ Add to Batch", "➕ Batch に追加")
        self._register_secondary_buttons(_btn_pa, _btn_pn, self._btn_add_presets)
        self._set_nonshrinking_button_width(_btn_pa, _btn_pn, self._btn_add_presets)
        self._btn_add_presets.clicked.connect(self._batch_add_presets)
        _preset_btn_row.addWidget(self._btn_add_presets)
        _bot_layout.addLayout(_preset_btn_row)

        self._btn_quick_export = QPushButton()
        set_text(self._btn_quick_export, "📤 Quick Export", "📤 クイック出力")
        self._btn_quick_export.clicked.connect(self._quick_export_presets)
        self._btn_quick_export.setFixedHeight(26)
        self._btn_quick_export.setStyleSheet(
            "QPushButton { background-color: #1a4a6b; color: white; font-weight: bold; font-size: 12px; border-radius: 4px; }"
            "QPushButton:hover { background-color: #1e5a80; }"
            "QPushButton:disabled { background-color: #444; color: #888; }"
        )
        _bot_layout.addWidget(self._btn_quick_export)

        _right_w.setMinimumWidth(max(
            180,
            _batch_title.sizeHint().width() + self._btn_bq_load.minimumWidth() + self._btn_preview_cover.sizeHint().width() + 64,
            self._batch_count_label.sizeHint().width()
            + _btn_bq_all.minimumWidth()
            + _btn_bq_none.minimumWidth()
            + self._btn_bq_remove.minimumWidth()
            + _btn_bq_clear.minimumWidth()
            + 72,
            _btn_pa.minimumWidth() + _btn_pn.minimumWidth() + self._btn_add_presets.minimumWidth() + 56,
            self._btn_batch_export_all.sizeHint().width() + 24,
            self._btn_quick_export.sizeHint().width() + 24,
        ))

        self._right_splitter.setSizes(self._default_right_splitter_sizes())

        # ── バッチ状態 ──
        self._export_dir: str = load_playlist_export_dir()
        self._batch_configs: List[_BatchConfig] = load_playlist_batch_configs()
        self._export_sigs = _LoadSignals()
        self._export_sigs.finished.connect(self._on_export_finished)
        self._export_sigs.error.connect(self._on_export_error)
        self._apply_secondary_button_theme()
        self._export_sigs.progress.connect(self._on_export_progress)
        self._batch_progress_dlg: Optional[QProgressDialog] = None
        self._batch_queue_list.itemChanged.connect(self._on_batch_item_changed)
        self._batch_queue_list.itemSelectionChanged.connect(self._update_batch_queue_actions)
        self._batch_refresh_queue()

        # スプリッタ初期サイズ: 既定の分割（右パネルの最小幅より狭いときは最小幅まで広がる）
        self._splitter.setSizes(list(self._DEFAULT_SPLITTER_SIZES))
        self._update_filter_export_ui()
        self._update_table_visual_mode()
        self._clear_preview()

    def _initialize_window_state(self, steam_id: Optional[str], initial_source_tab: str) -> None:
        """UI 構築前に必要な保持状態と非同期周辺オブジェクトを初期化する。"""
        # 現在表示中のエントリと、Snapshot / Maps 各タブの保持状態。
        # 将来的には view-state と data-state を別クラスへ分離したい。
        self._steam_id = steam_id
        self._all_entries: List[MapEntry] = []
        self._filtered: List[MapEntry] = []
        self._snapshot_all_entries: List[MapEntry] = []
        self._snapshot_filtered: List[MapEntry] = []
        self._maps_all_entries: List[MapEntry] = []
        self._maps_filtered: List[MapEntry] = []
        self._snapshot_source_key = "ss"
        self._maps_source_key = "bs"
        self._snapshot_loaded_source_key = ""
        self._maps_loaded_source_key = ""
        self._snapshot_loaded_steam_id = None
        # 一覧を読み込んだ時点のデータファイルの署名。保存した表示から復元した一覧は、いつのデータか不明なので None
        self._snapshot_loaded_signature: Optional[tuple] = None
        self._pending_load_signature: Optional[tuple] = None
        # 一覧に出ている ScoreSaber の値の方式（PPv2 / PPv3）。選択を変えても、値を差し替えるまでは前の方式のまま
        self._snapshot_pp_mode = ss_realm.load_mode()
        self._maps_loaded_steam_id = None
        self._pending_load_source_key = ""
        self._pending_load_maps_tab = False
        # 検索ごとに増える世代番号。段階表示のバッチが古いロード由来でないか判定する。
        self._load_generation = 0
        self._snapshot_last_load_text = "Last Loaded: -"
        self._maps_last_load_text = "Last Searched: -"
        self._snapshot_sort_mode = "status_desc"
        self._maps_sort_mode = "date_desc"

        # 非同期ロード / サムネイル / metadata 更新の通知口をまとめる。
        self._load_signals = _LoadSignals()
        self._load_signals.finished.connect(self._on_load_finished)
        self._load_signals.error.connect(self._on_load_error)
        self._load_signals.progress.connect(self._on_load_progress)
        self._load_signals.batch.connect(self._on_load_batch)
        self._load_signals.from_worker.connect(self._on_worker_signal)
        # 復元後のサービス列最新化（バックグラウンド）用。
        self._snapshot_refresh_signals = _SnapshotRefreshSignals()
        self._snapshot_refresh_signals.done.connect(self._on_snapshot_service_refresh_done)
        self._snapshot_refresh_signals.failed.connect(self._on_snapshot_service_refresh_failed)
        self._snapshot_refresh_signals.accsaber_updated.connect(self._on_accsaber_maps_updated)
        # 読み込んだ直後で、サービス列の値がまだ無いか（一覧は先に表示し、列は空欄にしておく）
        self._snapshot_columns_pending = False
        # サービス列を埋められなかった一覧か（出力できないようにする）
        self._snapshot_columns_failed = False
        # 列が空の間に選んだ並べ替え（列, 向き）。値が同じ行の順も揃うよう、埋めた後に同じ順で並べ直す
        self._pending_sorts: Optional[List[Tuple[int, Qt.SortOrder]]] = None
        # 列を埋めた・描き終えた後に、画面の状態を保存するか
        self._save_state_after_fill = False
        # 裏の表の値が変わったため、Snapshot タブに戻ったときに絞り込み直すか
        self._snapshot_refilter_needed = False
        # 最後に読み込んだ Open のファイルとサービス
        self._snapshot_loaded_open: Optional[Tuple[Path, str]] = None
        self._pending_load_open: Optional[Tuple[Path, str]] = None
        self._snapshot_restore_generation = 0
        # 裏で更新中の方式（更新していなければ None）
        self._snapshot_refresh_mode: Optional[str] = None
        self._replay_urls_before_refresh: Dict[int, Dict[str, str]] = {}
        ss_realm.add_listener(self._on_pp_mode_changed)
        ss_reweight_history.add_listener(self._apply_reweight_setting)
        self._preview_signals = _PreviewSignals()
        self._preview_signals.loaded.connect(self._on_preview_loaded)
        self._preview_signals.error.connect(self._on_preview_error)
        self._preview_signals.replay_links_resolved.connect(self._on_preview_replay_links_resolved)
        self._mtran_network = QNetworkAccessManager(self)
        self._mtran_network.setProxy(QNetworkProxy(QNetworkProxy.ProxyType.NoProxy))
        self._local_engine_job = None
        self._local_engine_preview = False
        # 「再試行」を押した譜面説明の依頼（キー）。その 1 回だけ、キャンセル後でも TinyHonyakuRouter にダウンロードを聞き直させる
        self._mtran_ask_download_key = None
        self._local_engine_consent = None
        self._mtran_reply: Optional[QNetworkReply] = None
        self._mtran_dialog: Optional[QDialog] = None
        # 譜面説明の自動翻訳：表示中の説明と設定の組を key にして、別の譜面の訳文を表示しない
        self._mtran_preview_reply: Optional[QNetworkReply] = None
        self._mtran_preview_key: Optional[tuple] = None
        self._mtran_preview_error: Tuple[Optional[tuple], str] = (None, "")
        self._mtran_translations: Dict[tuple, str] = {}
        self._mtran_preview_timer = QTimer(self)
        self._mtran_preview_timer.setSingleShot(True)
        self._mtran_preview_timer.setInterval(_MTRAN_DELAY_MS)
        self._mtran_preview_timer.timeout.connect(self._start_mtran_preview)
        self._mtran_probe_reply: Optional[QNetworkReply] = None
        # 接続確認は非同期。画面の表示を待たせないよう、起動処理が終わってから送る
        QTimer.singleShot(0, self, self._probe_mtran)
        self._thumbnail_signals = _ThumbnailSignals()
        self._thumbnail_signals.loaded.connect(self._on_thumbnail_loaded)
        self._thumbnail_signals.error.connect(self._on_thumbnail_error)
        self._beatsaver_meta_signals = _BeatSaverMetaSignals()
        self._beatsaver_meta_signals.finished.connect(self._on_beatsaver_meta_batch_finished)
        self._beatsaver_meta_signals.error.connect(self._on_beatsaver_meta_batch_error)
        self._bl_mapper_stats_signals = _BLMapperStatsSignals()
        self._bl_mapper_stats_signals.finished.connect(self._on_bl_mapper_stats_finished)
        self._bl_mapper_stats_signals.error.connect(self._on_bl_mapper_stats_error)
        self._bl_mapper_stats_signals.progress.connect(self._on_bl_mapper_stats_progress)

        self._preview_cache = {}
        self._thumbnail_cache = {}
        self._thumbnail_queue = []
        self._thumbnail_pending = set()
        self._thumbnail_active_url = ""
        self._installed_beatsaber_dir = ""
        self._installed_level_keys = set()
        self._installed_level_dirs = {}
        # 同じ key のフォルダが複数あるときのために、key ごとの全フォルダも持つ
        self._installed_level_all_dirs: Dict[str, List[Path]] = {}
        self._installed_hash_cache = installed_maps.InstalledHashCache(_INSTALLED_HASH_STORE)
        # 譜面フォルダのハッシュを別スレッドで計算する（画面のスレッドで多くのフォルダを読むと固まる）
        self._hash_worker: Optional[threading.Thread] = None
        self._hash_worker_dirs: List[Path] = []
        self._hash_worker_timer = QTimer(self)
        self._hash_worker_timer.setInterval(150)
        self._hash_worker_timer.timeout.connect(self._poll_hash_worker)
        # MapMemo のメモ（索引はフォルダを1回列挙して作り、本文は見えている行だけ読む）
        self._memo_dir: Optional[Path] = None
        self._memo_index: Dict[str, List[map_memo.MemoFile]] = {}
        self._reweight_charts = load_charts(_CACHE_DIR)
        self._reweight_stars = load_stars(_CACHE_DIR)
        self._star_delta_sorts: Dict[str, str] = {}  # タブごとの★の増減の並び（保存しない）
        self._show_reweights = ss_reweight_history.load_show()
        self._memo_index_error = ""
        self._memo_states: Dict[str, Tuple[List[map_memo.MemoFile], map_memo.MemoState]] = {}
        self._memo_search_texts: Dict[str, Tuple[List[map_memo.MemoFile], Tuple[str, ...]]] = {}
        # 表ごとの、最後に描画した entries と、最後に Memo 列で並べたときの値（Export も同じ値で並べる）
        self._memo_sort_entries: Dict[QTableWidget, List[MapEntry]] = {}
        self._memo_sort_keys: Dict[QTableWidget, Dict[str, Tuple[int, int]]] = {}
        self._row_height = 34
        self._restored_snapshot_state = None
        self._restored_maps_state = None
        self._highest_diff_only_snapshot = False
        self._highest_diff_only_maps = True
        self._bs_rating_sync = False
        self._bs_votes_sync = False
        self._bs_date_sync = False
        self._preview_token = 0
        self._preview_selection_token = 0
        self._current_preview_url = ""
        self._progress_dlg = None
        self._bl_mapper_stats_progress_dlg = None
        self._bl_mapper_stats_silent = False
        self._deferred_maps_restore_scheduled = False
        self._bl_api_session = make_session()
        self._replay_viewer_mode = "bl"
        self._bl_top_replay_cache = {}
        self._bl_preview_replay_index = None
        self._bl_preview_leaderboard_index = None
        # ScoreSaber リプレイ用: (hash, mode, diff) -> (leaderboard_id, own_score_id)
        self._ss_preview_score_index = None
        self._ss_top_replay_cache = {}
        self._chart_pending: OrderedDict[str, None] = OrderedDict()
        self._chart_attempted: set[str] = set()
        self._chart_active: set[str] = set()
        self._chart_timer = QTimer(self)
        self._chart_timer.setSingleShot(True)
        self._chart_timer.timeout.connect(self._queue_missing_charts)
        self._beatsaver_meta_pending_hashes = []
        self._beatsaver_meta_pending_set = set()
        self._beatsaver_meta_pending_seed_map = {}
        self._beatsaver_meta_inflight_hashes = set()
        self._beatsaver_meta_total_hashes = set()
        self._beatsaver_meta_completed_hashes = set()
        self._beatsaver_meta_active_hash = ""
        self._preview_description_text = ""
        self._preview_title_full_text = ui_text("No map selected", "マップが選択されていません")
        self._preview_title_is_placeholder = True
        self._render_jobs: Dict[QTableWidget, _RenderJob] = {}
        self._install_check_fixed = False
        self._pending_restore_entry = None
        self._initial_source_tab = initial_source_tab
        self._initial_restore_started = False
        self._skip_initial_snapshot_restore = False
        self._skip_maps_restore = False
        self._initial_center_pending = True

    def _build_base_layout(self) -> QVBoxLayout:
        """左右 split のベースレイアウトを作り、左ペイン root を返す。"""
        central = QWidget(self)
        self.setCentralWidget(central)
        main_layout = QHBoxLayout(central)
        main_layout.setSpacing(0)
        main_layout.setContentsMargins(4, 4, 4, 4)
        self._splitter = QSplitter(Qt.Orientation.Horizontal)
        self._splitter.setChildrenCollapsible(False)
        main_layout.addWidget(self._splitter)
        self.__cols = self._splitter
        left_widget = QWidget()
        root = QVBoxLayout(left_widget)
        root.setSpacing(4)
        root.setContentsMargins(2, 2, 2, 2)
        self._splitter.addWidget(left_widget)
        return root

    def _set_standard_button_height(self, *buttons: QPushButton, height: int = 26) -> None:
        """補助ボタン群の高さを揃える。"""
        for button in buttons:
            button.setMinimumHeight(height)

    def _set_nonshrinking_button_width(self, *buttons: QPushButton) -> None:
        """補助ボタンがレイアウト圧縮で潰れないように最小幅を固定する。"""
        for button in buttons:
            button.setSizePolicy(QSizePolicy.Policy.Fixed, QSizePolicy.Policy.Fixed)
            button.setMinimumWidth(max(button.minimumWidth(), button.sizeHint().width()))

    def _register_secondary_buttons(self, *buttons: QPushButton) -> None:
        """テーマ適用対象の補助ボタンとして登録する。"""
        self._set_standard_button_height(*buttons)
        self._secondary_buttons.extend(buttons)

    def _build_source_group(self, root: QVBoxLayout) -> None:
        """Source セクションと Maps 用の BeatSaver load 条件 UI を構築する。"""
        src_group = QGroupBox()
        set_text(src_group, "Source", "読み込み元")
        src_vbox = QVBoxLayout(src_group)
        src_vbox.setSpacing(4)
        src_vbox.setContentsMargins(6, 16, 6, 4)

        self._source_tabs = QTabWidget()
        self._source_tabs.setDocumentMode(True)
        self._source_tabs.setStyleSheet(self._source_tabs_stylesheet())
        # タブ行の右端に Default Layout ボタンを配置する
        self._btn_default_layout = QPushButton()
        set_text(self._btn_default_layout, "Default Layout", "デフォルトレイアウト")
        set_tooltip(
            self._btn_default_layout,
            "Reset window size, splitter positions, and row height",
            "ウィンドウのサイズ・分割位置・行の高さを既定値に戻します",
        )
        self._btn_default_layout.clicked.connect(self._on_default_layout)
        self._source_tabs.setCornerWidget(self._btn_default_layout, Qt.Corner.TopRightCorner)
        src_vbox.addWidget(self._source_tabs)

        snapshot_tab = QWidget()
        snapshot_layout = QVBoxLayout(snapshot_tab)
        snapshot_layout.setSpacing(4)
        snapshot_layout.setContentsMargins(0, 0, 0, 0)

        maps_tab = QWidget()
        maps_layout = QVBoxLayout(maps_tab)
        maps_layout.setSpacing(4)
        maps_layout.setContentsMargins(0, 0, 0, 0)

        self._source_tab_snapshot_idx = self._source_tabs.addTab(snapshot_tab, ui_text(*term("snapshot")))
        self._source_tab_maps_idx = self._source_tabs.addTab(maps_tab, ui_text(*term("maps")))

        self._src_group = QButtonGroup(self)
        self._rb_ss = QRadioButton(SOURCE_SS)
        self._rb_bl = QRadioButton(SOURCE_BL)
        self._rb_acc_rl = QRadioButton(SOURCE_ACC_RL)
        self._rb_bs = QRadioButton(SOURCE_BS)
        self._rb_open = QRadioButton()
        set_text(self._rb_open, SOURCE_OPEN, "プレイリストを開く")
        self._rb_ss.setChecked(True)
        self._secondary_buttons = []
        self._last_snapshot_source_button = self._rb_ss

        src_row1 = QHBoxLayout()
        src_row1.setSpacing(8)
        for index, radio in enumerate([self._rb_ss, self._rb_bl, self._rb_acc_rl]):
            self._src_group.addButton(radio, index)
            src_row1.addWidget(radio)
        src_row1.addStretch()
        snapshot_layout.addLayout(src_row1)

        src_row2 = QHBoxLayout()
        src_row2.setSpacing(8)
        self._src_group.addButton(self._rb_open, 5)
        src_row2.addWidget(self._rb_open)

        self._open_edit = QLineEdit()
        set_placeholder(self._open_edit, ".bplist / .json file path...", ".bplist / .json ファイルのパス...")
        self._open_edit.setEnabled(False)
        self._open_edit.setMinimumWidth(240)
        self._btn_browse = QPushButton()
        set_text(self._btn_browse, "Browse...", "参照...")
        self._register_secondary_buttons(self._btn_browse)
        self._btn_browse.setEnabled(False)
        self._btn_browse.clicked.connect(self._browse_bplist)
        self._svc_label = make_label("Service:", "サービス:")
        self._svc_label.setEnabled(False)
        self._svc_combo = QComboBox()
        self._svc_combo.addItem("None", userData="none")
        self._svc_combo.addItem("ScoreSaber", userData="scoresaber")
        self._svc_combo.addItem("BeatLeader", userData="beatleader")
        self._svc_combo.addItem("AccSaber", userData="accsaber_rl")
        self._svc_combo.setEnabled(False)
        self._svc_combo.currentIndexChanged.connect(self._on_svc_combo_changed)
        src_row2.addWidget(self._open_edit)
        src_row2.addWidget(self._btn_browse)
        src_row2.addWidget(self._svc_label)
        src_row2.addWidget(self._svc_combo)
        src_row2.addStretch()
        snapshot_layout.addLayout(src_row2)

        self._src_group.addButton(self._rb_bs, 4)

        self._btn_load = QPushButton()
        set_text(self._btn_load, "⏵  Load", "⏵  読み込み")
        self._btn_load.setMinimumHeight(28)
        self._btn_load.setMinimumWidth(90)
        self._btn_load.setStyleSheet(
            "QPushButton { background-color: #1976D2; color: white; font-weight: bold;"
            " border-radius: 4px; padding: 2px 10px; }"
            " QPushButton:hover { background-color: #1E88E5; }"
            " QPushButton:pressed { background-color: #1565C0; }"
            " QPushButton:disabled { background-color: #555; color: #aaa; }"
        )
        self._btn_load.clicked.connect(self._on_load_clicked)
        self._last_load_label = QLabel()
        self._show_last_load_text("Last Loaded: -")
        self._last_load_label.setStyleSheet("color: #aaa;")

        self._load_footer_widget = QWidget()
        load_footer_row = QHBoxLayout(self._load_footer_widget)
        load_footer_row.setContentsMargins(0, 0, 0, 0)
        load_footer_row.setSpacing(8)
        load_footer_row.addStretch()
        load_footer_row.addWidget(self._last_load_label)
        load_footer_row.addWidget(self._btn_load)

        self._snapshot_load_host = QWidget()
        self._snapshot_load_host.setContentsMargins(0, 0, 0, 0)
        self._snapshot_load_host_layout = QHBoxLayout()
        self._snapshot_load_host_layout.setContentsMargins(0, 0, 0, 0)
        self._snapshot_load_host_layout.setSpacing(0)
        self._snapshot_load_host.setLayout(self._snapshot_load_host_layout)
        src_vbox.addWidget(self._snapshot_load_host)

        self._bs_filter_row_widget = QWidget()
        bs_filter_rows = QVBoxLayout(self._bs_filter_row_widget)
        bs_filter_rows.setContentsMargins(0, 0, 0, 0)
        bs_filter_rows.setSpacing(4)
        bs_filter_row_top = QHBoxLayout()
        bs_filter_row_top.setContentsMargins(0, 0, 0, 0)
        bs_filter_row_top.setSpacing(8)
        bs_filter_row_middle = QHBoxLayout()
        bs_filter_row_middle.setContentsMargins(0, 0, 0, 0)
        bs_filter_row_middle.setSpacing(8)
        bs_filter_row_bottom = QHBoxLayout()
        bs_filter_row_bottom.setContentsMargins(0, 0, 0, 0)
        bs_filter_row_bottom.setSpacing(8)
        self._bs_filter_label = make_label("BeatSaver Load:", "BeatSaver の読み込み:")
        self._bs_query_label = make_label("Query:", "検索語:")
        self._bs_query_edit = QLineEdit()
        set_placeholder(self._bs_query_edit, "Optional BeatSaver API query", "BeatSaver API の検索語（任意）")
        set_tooltip(
            self._bs_query_edit,
            "Query sent to BeatSaver on Load. Leave blank for recent maps.",
            "読み込み時に BeatSaver API へ渡す検索語です。空欄の場合は新着を対象にします",
        )
        self._bs_query_edit.setMinimumWidth(180)
        self._bs_max_label = make_label("MAX:", "最大:")
        self._bs_max_maps = QSpinBox()
        self._bs_max_maps.setRange(1, 1000)
        self._bs_max_maps.setValue(1000)
        set_tooltip(self._bs_max_maps, "Maximum number of maps to fetch on Load", "読み込み時に取得する最大件数")
        self._bs_date_mode_group = QButtonGroup(self)
        self._bs_all_label = QRadioButton()
        set_text(self._bs_all_label, "All", "全期間")
        set_tooltip(self._bs_all_label, "Include all dates", "日付で絞り込みません（全期間が対象です）")
        self._bs_window_label = QRadioButton()
        set_text(self._bs_window_label, "Last", "直近")
        self._bs_days = QSpinBox()
        self._bs_days.setRange(1, 365)
        self._bs_days.setValue(7)
        self._bs_days.setSuffix(ui_text(" days", " 日"))
        add_language_listener(self._on_ui_language_changed)
        set_tooltip(self._bs_days, "Number of days to search back from today", "今日から何日前までを検索の対象にするか指定します")
        self._bs_from_label = QRadioButton()
        set_text(self._bs_from_label, "From / To", "期間")
        self._bs_from_date = QDateEdit()
        self._bs_from_date.setCalendarPopup(True)
        self._bs_from_date.setDisplayFormat("yyyy/MM/dd")
        self._bs_from_date.setMinimumWidth(120)
        set_tooltip(self._bs_from_date, "Fixed start date for the search", "固定の検索開始日")
        self._bs_to_label = make_label("To:", "〜")
        self._bs_to_date = QDateEdit()
        self._bs_to_date.setCalendarPopup(True)
        self._bs_to_date.setDisplayFormat("yyyy/MM/dd")
        self._bs_to_date.setMinimumWidth(120)
        set_tooltip(self._bs_to_date, "Fixed end date for the search", "固定の検索終了日")
        self._bs_to_latest_btn = QPushButton()
        set_text(self._bs_to_latest_btn, *term("latest"))
        set_tooltip(self._bs_to_latest_btn, "Set To date to today", "終了日を今日の日付に設定します")
        self._bs_date_mode_group.addButton(self._bs_all_label)
        self._bs_date_mode_group.addButton(self._bs_window_label)
        self._bs_date_mode_group.addButton(self._bs_from_label)
        self._bs_window_label.setChecked(True)
        self._bs_min_rating = QSlider(Qt.Orientation.Horizontal)
        self._bs_min_rating.setRange(0, 100)
        self._bs_min_rating.setValue(50)
        set_tooltip(self._bs_min_rating, "Minimum BeatSaver rating (%)", "BeatSaver rating (%) の下限")
        self._bs_min_rating.setFixedWidth(110)
        self._bs_load_filter_label = QLabel("BeatSaver:")
        self._bs_rating_label = QLabel("Rating ≥")
        self._bs_rating_value_label = QSpinBox()
        self._bs_rating_value_label.setRange(0, 100)
        self._bs_rating_value_label.setSuffix(" %")
        self._bs_rating_value_label.setValue(50)
        self._bs_rating_value_label.setFixedWidth(70)
        self._bs_min_votes = QSlider(Qt.Orientation.Horizontal)
        self._bs_min_votes.setRange(0, 1000)
        self._bs_min_votes.setValue(0)
        set_tooltip(self._bs_min_votes, "Minimum BeatSaver vote count", "BeatSaver votes の下限")
        self._bs_min_votes.setFixedWidth(110)
        self._bs_votes_value_label = QSpinBox()
        self._bs_votes_value_label.setRange(0, 1000)
        self._bs_votes_value_label.setValue(0)
        self._bs_votes_value_label.setFixedWidth(72)
        self._bs_votes_label = QLabel("Votes ≥")
        self._cb_bs_unranked = QCheckBox()
        set_text(self._cb_bs_unranked, "Unranked only", "Unranked のみ")
        self._cb_bs_unranked.setChecked(True)
        self._cb_bs_no_ai = QCheckBox()
        set_text(self._cb_bs_no_ai, "Exclude AI", "AI を除外")
        self._cb_bs_no_ai.setChecked(True)
        bs_filter_row_top.addWidget(self._bs_query_label)
        bs_filter_row_top.addWidget(self._bs_query_edit)
        bs_filter_row_top.addSpacing(18)
        bs_filter_row_top.addWidget(self._bs_max_label)
        bs_filter_row_top.addWidget(self._bs_max_maps)
        bs_filter_row_top.addSpacing(18)
        bs_filter_row_top.addWidget(self._cb_bs_unranked)
        bs_filter_row_top.addWidget(self._cb_bs_no_ai)
        bs_filter_row_top.addStretch()
        bs_filter_row_middle.addSpacing(6)
        bs_filter_row_middle.addWidget(self._bs_all_label)
        bs_filter_row_middle.addSpacing(18)
        bs_filter_row_middle.addWidget(self._bs_window_label)
        bs_filter_row_middle.addWidget(self._bs_days)
        bs_filter_row_middle.addSpacing(18)
        bs_filter_row_middle.addWidget(self._bs_from_label)
        bs_filter_row_middle.addWidget(self._bs_from_date)
        bs_filter_row_middle.addWidget(self._bs_to_label)
        bs_filter_row_middle.addWidget(self._bs_to_date)
        bs_filter_row_middle.addWidget(self._bs_to_latest_btn)
        bs_filter_row_middle.addStretch()
        bs_filter_row_bottom.addSpacing(6)
        bs_filter_row_bottom.addWidget(self._bs_load_filter_label)
        bs_filter_row_bottom.addWidget(self._bs_rating_label)
        bs_filter_row_bottom.addWidget(self._bs_min_rating)
        bs_filter_row_bottom.addWidget(self._bs_rating_value_label)
        bs_filter_row_bottom.addSpacing(18)
        bs_filter_row_bottom.addWidget(self._bs_votes_label)
        bs_filter_row_bottom.addWidget(self._bs_min_votes)
        bs_filter_row_bottom.addWidget(self._bs_votes_value_label)
        bs_filter_row_bottom.addStretch()
        self._maps_load_host = QWidget()
        self._maps_load_host.setContentsMargins(0, 0, 0, 0)
        self._maps_load_host_layout = QHBoxLayout()
        self._maps_load_host_layout.setContentsMargins(0, 0, 0, 0)
        self._maps_load_host_layout.setSpacing(0)
        self._maps_load_host.setLayout(self._maps_load_host_layout)
        bs_filter_row_bottom.addWidget(self._maps_load_host)
        bs_filter_rows.addLayout(bs_filter_row_top)
        bs_filter_rows.addLayout(bs_filter_row_middle)
        bs_filter_rows.addLayout(bs_filter_row_bottom)
        self._bs_days.valueChanged.connect(self._sync_bs_dates_from_days)
        self._bs_from_date.dateChanged.connect(self._sync_bs_days_from_dates)
        self._bs_to_date.dateChanged.connect(self._sync_bs_days_from_dates)
        self._bs_all_label.toggled.connect(self._on_bs_date_mode_toggled)
        self._bs_window_label.toggled.connect(self._on_bs_date_mode_toggled)
        self._bs_from_label.toggled.connect(self._on_bs_date_mode_toggled)
        self._bs_to_latest_btn.clicked.connect(self._set_bs_to_latest)
        self._bs_min_rating.valueChanged.connect(self._on_bs_source_rating_changed)
        self._bs_min_votes.valueChanged.connect(self._on_bs_source_votes_changed)
        self._bs_rating_value_label.valueChanged.connect(self._on_bs_source_rating_changed)
        self._bs_votes_value_label.valueChanged.connect(self._on_bs_source_votes_changed)
        self._register_secondary_buttons(self._bs_to_latest_btn)
        maps_layout.addWidget(self._bs_filter_row_widget)
        self._set_load_footer_host(self._snapshot_load_host)

        self._src_group.buttonToggled.connect(self._on_source_changed)
        self._source_tabs.currentChanged.connect(self._on_source_tab_changed)
        root.addWidget(src_group)

    def _build_filter_group(self, root: QVBoxLayout) -> None:
        """Loaded List Filter セクションを構築する。"""
        filter_group = QGroupBox()
        set_text(filter_group, "Loaded List Filter", "読み込んだリストの絞り込み")
        filter_layout = QVBoxLayout(filter_group)
        filter_layout.setSpacing(6)
        filter_layout.setContentsMargins(6, 16, 6, 9)
        filter_row1 = QHBoxLayout()
        filter_row1.setSpacing(8)
        filter_row2 = QHBoxLayout()
        filter_row2.setSpacing(8)

        filter_row1.addSpacing(6)
        self._star_label = QLabel("★ Stars:")
        filter_row1.addWidget(self._star_label)
        self._star_min = QDoubleSpinBox()
        self._star_min.setRange(0.0, 20.0)
        self._star_min.setDecimals(1)
        self._star_min.setSingleStep(0.5)
        self._star_min.setValue(0.0)
        self._star_min.setFixedWidth(68)
        self._star_min.valueChanged.connect(self._apply_filter)
        filter_row1.addWidget(self._star_min)
        self._star_sep_label = QLabel("–")
        filter_row1.addWidget(self._star_sep_label)
        self._star_max = QDoubleSpinBox()
        self._star_max.setRange(0.0, 20.0)
        self._star_max.setDecimals(1)
        self._star_max.setSingleStep(0.5)
        self._star_max.setValue(20.0)
        self._star_max.setFixedWidth(68)
        self._star_max.valueChanged.connect(self._apply_filter)
        filter_row1.addWidget(self._star_max)

        filter_row1.addSpacing(6)
        filter_row1.addWidget(make_label("Reweight:", "リウェイト:"))
        self._reweight_combo = QComboBox()
        self._reweight_combo.setSizeAdjustPolicy(QComboBox.SizeAdjustPolicy.AdjustToContents)
        self._reweight_combo.addItem(ui_text("None", "指定なし"), "")
        set_tooltip(
            self._reweight_combo,
            "Select a period to show the ScoreSaber ★ change column.\n"
            "Click its header to switch between buffs first and nerfs first.\n"
            "v3: current PPv3 ★ minus the PPv2.9 ★ before PPv3.",
            "時期を選ぶと、ScoreSaber の★の増減の列を表示します。\n"
            "列の見出しをクリックすると、バフ順とナーフ順が切り替わります。\n"
            "v3 は「現在の PPv3 の★ − v3 適用前の PPv2.9 の★」です。",
        )
        self._reweight_combo.currentIndexChanged.connect(lambda _index: self._apply_star_delta_period())
        filter_row1.addWidget(self._reweight_combo)
        self._update_reweight_periods()

        self._cat_filter_label = make_label("Category:", "カテゴリ:")
        self._cat_filter_label.setVisible(False)
        filter_row1.addWidget(self._cat_filter_label)
        self._cb_cat_true = QCheckBox("True")
        self._cb_cat_true.setChecked(True)
        self._cb_cat_true.setVisible(False)
        self._cb_cat_true.toggled.connect(self._apply_filter)
        self._cb_cat_standard = QCheckBox("Standard")
        self._cb_cat_standard.setChecked(True)
        self._cb_cat_standard.setVisible(False)
        self._cb_cat_standard.toggled.connect(self._apply_filter)
        self._cb_cat_tech = QCheckBox("Tech")
        self._cb_cat_tech.setChecked(True)
        self._cb_cat_tech.setVisible(False)
        self._cb_cat_tech.toggled.connect(self._apply_filter)
        filter_row1.addWidget(self._cb_cat_true)
        filter_row1.addWidget(self._cb_cat_standard)
        filter_row1.addWidget(self._cb_cat_tech)

        self._bs_post_filter_widget = QWidget()
        filter_row3 = QHBoxLayout(self._bs_post_filter_widget)
        filter_row3.setContentsMargins(0, 0, 0, 0)
        filter_row3.setSpacing(7)
        self._bs_post_filter_label = QLabel("BeatSaver:")
        self._bs_filter_rating_label = QLabel("Rating ≥")
        self._bs_filter_min_rating = QSlider(Qt.Orientation.Horizontal)
        self._bs_filter_min_rating.setRange(0, 100)
        self._bs_filter_min_rating.setValue(50)
        self._bs_filter_min_rating.setFixedWidth(110)
        self._bs_filter_min_rating.valueChanged.connect(self._on_bs_filter_rating_changed)
        self._bs_filter_rating_value_label = QSpinBox()
        self._bs_filter_rating_value_label.setRange(0, 100)
        self._bs_filter_rating_value_label.setSuffix(" %")
        self._bs_filter_rating_value_label.setValue(50)
        self._bs_filter_rating_value_label.setFixedWidth(70)
        self._bs_filter_rating_value_label.valueChanged.connect(self._on_bs_filter_rating_changed)
        
        self._bs_filter_votes_label = QLabel("Votes ≥")
        self._bs_filter_min_votes = QSlider(Qt.Orientation.Horizontal)
        self._bs_filter_min_votes.setRange(0, 1000)
        self._bs_filter_min_votes.setValue(0)
        self._bs_filter_min_votes.setFixedWidth(110)
        self._bs_filter_min_votes.valueChanged.connect(self._on_bs_filter_votes_changed)
        self._bs_filter_votes_value_label = QSpinBox()
        self._bs_filter_votes_value_label.setRange(0, 1000)
        self._bs_filter_votes_value_label.setValue(0)
        self._bs_filter_votes_value_label.setFixedWidth(72)
        self._bs_filter_votes_value_label.valueChanged.connect(self._on_bs_filter_votes_changed)
        self._mapper_played_filter_label = QLabel("Mapper Played (MP) ≥")
        self._mapper_played_filter_slider = QSlider(Qt.Orientation.Horizontal)
        self._mapper_played_filter_slider.setRange(0, 5000)
        self._mapper_played_filter_slider.setValue(0)
        self._mapper_played_filter_slider.setFixedWidth(110)
        set_tooltip(
            self._mapper_played_filter_slider,
            "Minimum cached Mapper Played count",
            "保存済みの Mapper Played の数の下限",
        )
        self._mapper_played_filter_slider.valueChanged.connect(self._on_mapper_played_filter_changed)
        self._mapper_played_filter_value = QSpinBox()
        self._mapper_played_filter_value.setRange(0, 5000)
        self._mapper_played_filter_value.setValue(0)
        self._mapper_played_filter_value.setFixedWidth(72)
        self._mapper_played_filter_value.valueChanged.connect(self._on_mapper_played_filter_changed)
        filter_row3.addSpacing(6)
        filter_row3.addWidget(self._bs_post_filter_label)
        filter_row3.addWidget(self._bs_filter_rating_label)
        filter_row3.addWidget(self._bs_filter_min_rating)
        filter_row3.addWidget(self._bs_filter_rating_value_label)
        filter_row3.addSpacing(18)
        filter_row3.addWidget(self._bs_filter_votes_label)
        filter_row3.addWidget(self._bs_filter_min_votes)
        filter_row3.addWidget(self._bs_filter_votes_value_label)
        filter_row3.addSpacing(18)
        filter_row3.addWidget(self._mapper_played_filter_label)
        filter_row3.addWidget(self._mapper_played_filter_slider)
        filter_row3.addWidget(self._mapper_played_filter_value)
        filter_row1.addWidget(self._bs_post_filter_widget)
        filter_row1.addStretch()
        self._bs_to_date.setDate(QDate.currentDate())
        self._sync_bs_dates_from_days()
        self._apply_bs_date_mode_ui()
        self._set_bs_rating_value(50)
        self._set_bs_votes_value(0)
        self._count_label = make_label("0 maps", "0 マップ")
        filter_row1.addWidget(self._count_label)

        filter_row2.addWidget(make_label("🔍 Song: ", "🔍 曲: "))
        self._search_edit = QLineEdit()
        set_placeholder(self._search_edit, "Filter loaded rows by song / author / mapper...", "曲名・作者・マッパーで絞り込み...")
        set_tooltip(
            self._search_edit,
            "Filter the loaded list. Separate keywords with spaces to match all of them.",
            "読み込み後の一覧を絞り込みます。スペースで区切ると、複数のキーワードで AND 検索ができます",
        )
        # 入力欄を2つ並べても、ウィンドウの最小の幅がほとんど増えないようにする
        self._search_edit.setMinimumWidth(64)
        self._search_edit.textChanged.connect(self._apply_filter)
        filter_row2.addWidget(self._search_edit)
        filter_row2.addWidget(make_label("📝 Memo:", "📝 メモ:"))
        self._memo_search_edit = QLineEdit()
        set_placeholder(self._memo_search_edit, "Filter by memo text...", "メモの文字で絞り込み...")
        set_tooltip(self._memo_search_edit, *_MEMO_SEARCH_TOOLTIP)
        self._memo_search_edit.setMinimumWidth(64)
        self._memo_search_warning = self._memo_search_edit.addAction(
            self.style().standardIcon(QStyle.StandardPixmap.SP_MessageBoxWarning),
            QLineEdit.ActionPosition.TrailingPosition,
        )
        self._memo_search_warning.setVisible(False)
        self._memo_search_edit.textChanged.connect(self._apply_filter)
        filter_row2.addWidget(self._memo_search_edit)

        filter_row2.addSpacing(8)
        filter_row2.addWidget(make_label("Status:", "状態:"))
        self._cb_sts_cleared = QCheckBox()
        set_text(self._cb_sts_cleared, "Cleared ✔", "クリア ✔")
        self._cb_sts_cleared.setChecked(True)
        self._cb_sts_cleared.toggled.connect(self._apply_filter)
        self._cb_sts_nf = QCheckBox("NF ⚠")
        self._cb_sts_nf.setChecked(True)
        self._cb_sts_nf.toggled.connect(self._apply_filter)
        self._cb_sts_unplayed = QCheckBox()
        set_text(self._cb_sts_unplayed, "Unplayed ✖", "未プレイ ✖")
        self._cb_sts_unplayed.setChecked(True)
        self._cb_sts_unplayed.toggled.connect(self._apply_filter)
        self._cb_sts_queued = QCheckBox()
        set_text(self._cb_sts_queued, "Que [Q]", "キュー [Q]")
        self._cb_sts_queued.setChecked(False)
        self._cb_sts_queued.toggled.connect(self._apply_filter)
        self._cb_bs_not_downloaded = QCheckBox()
        set_text(self._cb_bs_not_downloaded, "Not downloaded", "未ダウンロード")
        self._cb_bs_not_downloaded.setChecked(True)
        set_tooltip(
            self._cb_bs_not_downloaded,
            "Show maps not downloaded to Beat Saber",
            "Beat Saber に未ダウンロードのマップを表示します",
        )
        self._cb_bs_not_downloaded.toggled.connect(self._apply_filter)
        self._cb_bs_downloaded = QCheckBox()
        set_text(self._cb_bs_downloaded, "Downloaded", "ダウンロード済み")
        self._cb_bs_downloaded.setChecked(True)
        set_tooltip(self._cb_bs_downloaded, "Show maps downloaded to Beat Saber", "Beat Saber にダウンロード済みのマップを表示します")
        self._cb_bs_downloaded.toggled.connect(self._apply_filter)
        self._cb_top_diff_only = QCheckBox()
        set_text(self._cb_top_diff_only, "Highest diff only", "最高難易度のみ")
        set_tooltip(
            self._cb_top_diff_only,
            "Show only the highest difficulty when a map has multiple difficulties",
            "複数の難易度がある場合、最高難易度のマップのみを表示します",
        )
        self._cb_top_diff_only.setChecked(self._highest_diff_only_snapshot)
        self._cb_top_diff_only.toggled.connect(self._on_top_diff_only_toggled)
        filter_row2.addWidget(self._cb_sts_cleared)
        filter_row2.addWidget(self._cb_sts_nf)
        filter_row2.addWidget(self._cb_sts_unplayed)
        filter_row2.addWidget(self._cb_sts_queued)
        filter_row2.addWidget(self._cb_bs_not_downloaded)
        filter_row2.addWidget(self._cb_bs_downloaded)
        filter_row2.addWidget(self._cb_top_diff_only)
        filter_row2.addStretch()
        self._btn_filter_reset = QPushButton()
        set_text(self._btn_filter_reset, "Reset", "リセット")
        self._register_secondary_buttons(self._btn_filter_reset)
        self._btn_filter_reset.clicked.connect(self._on_reset_filters_clicked)
        filter_row2.addWidget(self._btn_filter_reset)

        filter_layout.addLayout(filter_row1)
        filter_layout.addLayout(filter_row2)
        root.addWidget(filter_group)

    def _build_export_group(self, root: QVBoxLayout) -> None:
        """Export セクションを構築する。"""
        export_group = QGroupBox()
        set_text(export_group, "Export", "出力")
        export_row = QHBoxLayout(export_group)
        export_row.setSpacing(12)

        export_row.addWidget(make_label("Style:  ", "形式:  "))
        self._export_style_grp = QButtonGroup(self)
        self._rb_exp_single = QRadioButton()
        set_text(self._rb_exp_single, "Single file", "1 ファイル")
        set_tooltip(self._rb_exp_single, "Export as a single file", "単一ファイルとして出力します")
        self._rb_exp_split = QRadioButton()
        set_text(self._rb_exp_split, "Split by ★", "★ごとに分割")
        set_tooltip(self._rb_exp_split, "Export a separate file for each star rating", "★ごとにファイルを分割して出力します")
        self._rb_exp_split_alt = QRadioButton()
        set_text(self._rb_exp_split_alt, "Split by Month", "月ごとに分割")
        set_tooltip(self._rb_exp_split_alt, "Export a separate file for each month", "月ごとにファイルを分割して出力します")
        self._rb_exp_split_alt.setVisible(False)

        self._rb_exp_single.setChecked(True)
        self._export_style_grp.addButton(self._rb_exp_single, 0)
        self._export_style_grp.addButton(self._rb_exp_split, 1)
        self._export_style_grp.addButton(self._rb_exp_split_alt, 2)
        export_row.addWidget(self._rb_exp_single)
        export_row.addWidget(self._rb_exp_split)
        export_row.addWidget(self._rb_exp_split_alt)

        export_row.addSpacing(16)
        export_row.addWidget(make_label("Sort:", "並び順:"))
        self._sort_label = QLabel("★ ↑")
        self._sort_label.setStyleSheet("color: #aaa; font-style: italic;")
        set_tooltip(
            self._sort_label,
            "Click a table header to change the sort order shown here",
            "一覧の見出しをクリックして並び順を変更すると、ここに反映されます",
        )
        export_row.addWidget(self._sort_label)

        self._export_info_label = QLabel("")
        export_row.addWidget(self._export_info_label)
        export_row.addStretch()

        self._btn_export = QPushButton()
        set_text(self._btn_export, "📤 Export", "📤 出力")
        set_tooltip(
            self._btn_export,
            "Export the filtered maps to bplist using the selected Style and Sort.\n"
            "Choose a destination folder when splitting the output.",
            "絞り込み中のマップを、選択した「形式」と「並び順」で bplist に出力します。\n"
            "分割出力の場合は保存フォルダを選択してください。",
        )
        self._btn_export.clicked.connect(self._on_export)
        self._apply_export_button_theme()
        export_row.addWidget(self._btn_export)

        self._btn_add_to_batch = QPushButton()
        set_text(self._btn_add_to_batch, "➕ Add to Batch", "➕ Batch に追加")
        self._register_secondary_buttons(self._btn_add_to_batch)
        set_tooltip(
            self._btn_add_to_batch,
            "Add the filtered maps to the Batch Export queue with the selected Style and Sort.",
            "絞り込み中のマップを Batch 出力のキューに追加します。\n"
            "「形式」「並び順」の設定も反映されます。",
        )
        self._btn_add_to_batch.clicked.connect(self._add_to_batch)
        export_row.addWidget(self._btn_add_to_batch)

        root.addWidget(export_group)

    def showEvent(self, event) -> None:  # type: ignore[override]
        """初回表示時にだけ保存済み状態の復元処理を起動する。"""
        super().showEvent(event)
        self._chart_timer.start(200)
        # 一度閉じると closeEvent でイベントフィルタを外すため、再表示のたびに
        # 付け直して ↑↓ 等での一覧移動が効くようにする（重複登録を避けて再登録）。
        app = QApplication.instance()
        if app is not None:
            app.removeEventFilter(self)
            app.installEventFilter(self)
        # 閉じている間は翻訳を要求しないので、開いたときに表示中の譜面説明を翻訳する
        if not event.spontaneous():
            self._show_preview_description()
            # 導入の案内を出しているときは、閉じている間に MTranServer を入れた・起動したかを確かめ直す
            self._reprobe_mtran_if_unavailable()
        # 非表示中に一覧が再構築された場合は、表示後の行にボタンを補う。
        self._schedule_hydrate(self._table)
        if self._initial_restore_started:
            return
        self._initial_restore_started = True
        QTimer.singleShot(0, self._finish_initial_restore)

    def _finish_initial_restore(self) -> None:
        # 初回表示時は「前回の画面状態の復元」と「Maps 側の保存済み一覧の復元」が
        # 別経路になっているため、ここでダイアログ表示の起点をまとめる。
        close_progress = False
        skip_snapshot_restore = self._skip_initial_snapshot_restore
        self._skip_initial_snapshot_restore = False
        if has_saved_playlist_window_state():
            self._show_load_progress_dialog(ui_text("Loading saved view...", "保存した表示を読み込み中..."))
            close_progress = True
        try:
            self._right_sizes_restored = False
            self._load_window_state()
            # 保存した大きさ・既定の大きさが作業領域より大きいときは収める
            self._fit_window_to_screen()
            if not self._right_sizes_restored:
                # 保存が無いときは、表示後の高さで譜面詳細を中身に要る高さにする
                self._apply_default_right_splitter_sizes()
            if self._initial_center_pending:
                self._center_on_screen()
                self._initial_center_pending = False
            self.select_source_tab(self._initial_source_tab)
            if not skip_snapshot_restore:
                self._restore_saved_snapshot_state()
            if self._skip_maps_restore:
                # Maps ボタンから直接開いた場合は、保存済み一覧の復元をせず
                # 空の Maps タブを即座に表示する（すぐ Search するため）。
                self._restored_maps_state = None
            if self._is_maps_tab() and self._restored_maps_state:
                self._show_load_progress_dialog(ui_text(f"Restoring {term('maps')[0]} view...", f"{term('maps')[1]}の表示を復元中..."))
                self._schedule_deferred_maps_restore()
                close_progress = False
            self._update_filter_export_ui()
            self._update_table_visual_mode()
            self._clear_preview()
        finally:
            if close_progress:
                self._close_load_progress_dialog()

    def _center_on_screen(self) -> None:
        """現在の画面中央へウィンドウを移動する。"""
        screen = self.screen() or QApplication.primaryScreen()
        if screen is None:
            return
        frame = self.frameGeometry()
        frame.moveCenter(screen.availableGeometry().center())
        self.move(frame.topLeft())

    def _schedule_deferred_maps_restore(self) -> None:
        """Maps 復元をイベントループ後へ遅延登録する。"""
        if self._deferred_maps_restore_scheduled or not self._restored_maps_state:
            return
        self._deferred_maps_restore_scheduled = True
        QTimer.singleShot(1, self._restore_saved_maps_state_deferred)

    def _restore_saved_maps_state_deferred(self) -> None:
        """保存済み Maps 一覧の復元を進捗ダイアログ付きで実行する。"""
        self._deferred_maps_restore_scheduled = False
        self._show_load_progress_dialog(ui_text(f"Restoring {term('maps')[0]} view...", f"{term('maps')[1]}の表示を復元中..."))
        try:
            self._restore_saved_maps_state()
        finally:
            self._close_load_progress_dialog()
        self._maybe_start_auto_mapper_load_new()

    def _maybe_start_auto_mapper_load_new(self) -> None:
        """条件を満たす場合だけ Maps 表示後の Mapper cache 更新を自動実行する。"""
        if not self._steam_id:
            return
        if not self._is_maps_tab():
            return
        if not self._maps_all_entries:
            return
        if not _load_mapper_load_new_after_maps_setting():
            return
        if not self._btn_mapper_top.isEnabled():
            return
        self._start_bl_mapper_stats_task("since", silent=True)

    def _create_playlist_table(self) -> QTableWidget:
        """Playlist / Maps 共通の一覧テーブルを初期設定込みで生成する。"""
        table = _PlaylistTableWidget(0, _COL_COUNT + 1, self)
        table._mapper_counts = {}
        table._column_profile = None
        table._saved_widths = [0] * _COL_COUNT
        table.setHorizontalHeaderLabels([*_COL_LABELS, _STAR_DELTA_HEADER])
        # 見出しを最初に押したときはバフ順（増減の大きい順）
        table.horizontalHeaderItem(_STAR_DELTA_COL).setData(
            Qt.ItemDataRole.InitialSortOrderRole, Qt.SortOrder.DescendingOrder.value)
        table.setColumnHidden(_STAR_DELTA_COL, True)
        table.setColumnWidth(_STAR_DELTA_COL, 58)
        for col, (_, _, label, ja) in enumerate(_STATS_COLUMNS, _STATS_START):
            item = table.horizontalHeaderItem(col)
            item.setText(_MISS_HEADER)
            set_tooltip(item, label, ja)
        # Memo 列は、ほかの列から移って最初に押したときは新しい順
        memo_header = table.horizontalHeaderItem(_COL_MEMO)
        memo_header.setData(Qt.ItemDataRole.InitialSortOrderRole, Qt.SortOrder.DescendingOrder.value)
        _deleg = _NoFocusItemDelegate(table)
        table.setItemDelegate(_deleg)
        table.viewport().installEventFilter(_deleg)
        # 行の再構築（検索・フィルタ）や並べ替え・スクロールで、読み取り専用エディタが
        # 元のセルから切り離されて画面に残ることがあるため、これらの契機で必ず閉じる。
        _model = table.model()
        if _model is not None:
            # 行が消える「前」に閉じる。消えた後だとビューがセルとの対応を失い、
            # closeEditor が効かずエディタが取り残される。
            _model.rowsAboutToBeRemoved.connect(lambda *_: _deleg.close_open_editors())
            _model.modelAboutToBeReset.connect(lambda *_: _deleg.close_open_editors())
            _model.layoutAboutToBeChanged.connect(lambda *_: _deleg.close_open_editors())
        table.horizontalHeader().sortIndicatorChanged.connect(lambda *_: _deleg.close_open_editors())
        table.verticalScrollBar().valueChanged.connect(lambda *_: _deleg.close_open_editors())
        table.setFocusPolicy(Qt.FocusPolicy.NoFocus)
        # Song / Mapper / Author 列はダブルクリックで読み取り専用エディタを開き、
        # 文字を選択してコピーできるようにする（他列は編集不可のデリゲートで抑止）。
        table.setEditTriggers(QAbstractItemView.EditTrigger.DoubleClicked)
        table.setSelectionBehavior(QAbstractItemView.SelectionBehavior.SelectRows)
        table.setSelectionMode(QAbstractItemView.SelectionMode.ExtendedSelection)
        # Qt が並べ替える前に Memo 列の値を更新するため、setSortingEnabled より先につなぐ
        table.horizontalHeader().sortIndicatorChanged.connect(
            lambda col, order, current_table=table: self._on_sort_indicator_changed(current_table, col, order)
        )
        table.setSortingEnabled(True)
        table.setAlternatingRowColors(True)
        table.setShowGrid(False)
        table.setStyleSheet(self._playlist_table_stylesheet())
        table.verticalHeader().setDefaultSectionSize(self._row_height)
        table.verticalHeader().setVisible(False)

        hdr = table.horizontalHeader()
        # 行選択時も全列の見出しを通常書体で表示する。
        hdr.setHighlightSections(False)
        hdr.setSectionResizeMode(QHeaderView.ResizeMode.Interactive)
        hdr.setStretchLastSection(True)
        hdr.setSectionsMovable(True)
        self._apply_default_column_order(table)
        hdr.sectionClicked.connect(self._on_header_clicked)
        hdr.setStyle(_SwapSortArrowStyle())

        for col in range(_STATS_START, _STATS_END):
            table.setColumnWidth(col, 68)
        table.setColumnWidth(_COL_STATUS, 52)
        table.setColumnWidth(_COL_COVER, self._thumbnail_edge_size())
        table.setColumnWidth(_COL_SONG, 260)
        table.setColumnWidth(_COL_MEMO, _BUTTON_COLUMN_WIDTH)
        table.setColumnWidth(_COL_ONECLICK, _BUTTON_COLUMN_WIDTH)
        table.setColumnWidth(_COL_DELETE, _BUTTON_COLUMN_WIDTH)
        table.setColumnWidth(_COL_SOURCE_DATE, 112)
        table.setColumnWidth(_COL_DURATION, 40)
        table.setColumnWidth(_COL_DIFF, 26)
        table.setColumnWidth(_COL_MODE, 42)
        self._apply_default_metric_widths(table)
        table.setColumnWidth(_COL_SS_PLAYED, 110)
        table.setColumnWidth(_COL_SS_RANK, 60)
        table.setColumnWidth(_COL_SS_STARS, 52)
        table.setColumnWidth(_COL_SS_ACC, 64)
        table.setColumnWidth(_COL_SS_PP, 52)
        table.setColumnWidth(_COL_BL_PLAYED, 110)
        table.setColumnWidth(_COL_BL_RANK, 60)
        table.setColumnWidth(_COL_BL_STARS, 52)
        table.setColumnWidth(_COL_BL_ACC, 64)
        table.setColumnWidth(_COL_BL_PP, 52)
        table.setColumnWidth(_COL_BL_WATCHED, 36)
        table.setColumnWidth(_COL_ACC_CAT, 70)
        table.setColumnWidth(_COL_ACC_COMPLEXITY, 58)
        table.setColumnWidth(_COL_ACC_ACC, 64)
        table.setColumnWidth(_COL_ACC_AP, 52)
        table.setColumnWidth(_COL_ACC_RANK, 60)
        table.setColumnWidth(_COL_RL_PLAYED, 110)
        table.setColumnWidth(_COL_RL_CAT, 70)
        table.setColumnWidth(_COL_RL_COMPLEXITY, 58)
        table.setColumnWidth(_COL_RL_ACC, 64)
        table.setColumnWidth(_COL_RL_AP, 52)
        table.setColumnWidth(_COL_RL_RANK, 60)
        table.setColumnWidth(_COL_BS_RATE, 76)
        table.setColumnWidth(_COL_BS_UPVOTES, 50)
        table.setColumnWidth(_COL_BS_DOWNVOTES, 50)
        for col in _FC_COLUMNS.values():
            table.setColumnWidth(col, 46)
        table.setColumnWidth(_COL_MOD, 45)
        table.setColumnWidth(_COL_AUTHOR, 140)
        table.setColumnWidth(_COL_MAPPER, 120)
        table.setColumnWidth(_COL_BL_MAPPER_PLAYED, 68)
        table.setColumnWidth(_COL_BL_WATCHED, 36)
        table.setColumnWidth(_COL_BL_MAPS_PLAYED, 110)
        table.setColumnWidth(_COL_BL_MAPS_WATCHED, 36)
        table.setItemDelegateForColumn(_COL_DIFF, self._transparent_selection_delegate)
        table.itemSelectionChanged.connect(self._update_selection_status)
        table.itemSelectionChanged.connect(self._update_preview_from_selection)
        table.itemSelectionChanged.connect(table.viewport().update)
        table.verticalScrollBar().valueChanged.connect(lambda _value, current_table=table: self._hydrate_visible_row_widgets(current_table))
        # リサイズで新しく見えるようになった行にもセルウィジェットを作る
        table.verticalScrollBar().rangeChanged.connect(
            lambda *_args, current_table=table: self._schedule_hydrate(current_table)
        )
        return table

    def _schedule_hydrate(self, table: QTableWidget) -> None:
        """イベントループへ戻ってから、見えている行のセルウィジェットを作る。"""
        QTimer.singleShot(0, table, lambda: self._hydrate_visible_row_widgets(table))

    def _on_sort_indicator_changed(self, table: QTableWidget, col: int, order: Qt.SortOrder) -> None:
        """Memo 列なら並べ替えの前に最新のメモを読む。並べ替え後に見える行のセルウィジェットも作る。"""
        if col == _COL_MEMO:
            self._refresh_memo_index()
            self._capture_memo_sort_keys(table)
            self._set_memo_sort_values(table, order)
        if table is self._snapshot_table and self._pending_sorts is not None:
            if not table.isSortingEnabled():
                self._pending_sorts.pop()  # 描いている間は、最後に選んだ並べ替えだけが効く
            self._pending_sorts.append((col, order))
        self._schedule_hydrate(table)

    def _visible_snapshot_service_columns(self) -> Dict[str, Tuple[int, ...]]:
        """Snapshot タブでサービス別に表示する列グループ定義を返す。"""
        return {
            "scoresaber": (_COL_SS_PLAYED, _COL_SS_RANK, _COL_SS_STARS, _COL_SS_ACC, _COL_SS_PP),
            "beatleader": (_COL_BL_PLAYED, _COL_BL_RANK, _COL_BL_STARS, _COL_BL_ACC, _COL_BL_PP),
            "accsaber": (_COL_ACC_PLAYED, _COL_ACC_CAT, _COL_ACC_COMPLEXITY, _COL_ACC_ACC, _COL_ACC_AP, _COL_ACC_RANK),
            "accsaber_reloaded": (_COL_RL_PLAYED, _COL_RL_CAT, _COL_RL_COMPLEXITY, _COL_RL_ACC, _COL_RL_AP, _COL_RL_RANK),
        }

    def _current_snapshot_service_name(self) -> str:
        """現在の Snapshot 系ソース選択をサービス名へ正規化して返す。"""
        if self._rb_ss.isChecked():
            return "scoresaber"
        if self._rb_bl.isChecked():
            return "beatleader"
        if self._rb_acc_rl.isChecked():
            return "accsaber_reloaded"
        svc = str(self._svc_combo.currentData() or "none")
        return {
            "scoresaber": "scoresaber",
            "beatleader": "beatleader",
            "accsaber": "accsaber_reloaded",
            "accsaber_rl": "accsaber_reloaded",
        }.get(svc, "scoresaber")

    def _set_table_header_item(
        self,
        col: int,
        text: str,
        icon_path: Optional[Path] = None,
        tooltip: Optional[Tuple[str, str]] = None,
    ) -> None:
        """指定列のヘッダ文言・アイコン・ツールチップをまとめて更新する。"""
        item = self._table.horizontalHeaderItem(col)
        if item is None:
            item = QTableWidgetItem()
            self._table.setHorizontalHeaderItem(col, item)
        item.setText(text)
        english, japanese = tooltip or (text, _HEADER_TOOLTIP_JA.get(text, text))
        set_tooltip(item, english, japanese)
        if icon_path is not None and icon_path.exists():
            item.setIcon(QIcon(str(icon_path)))
        else:
            item.setIcon(QIcon())

    def _is_maps_tab(self, index: Optional[int] = None) -> bool:
        """指定 index または現在タブが Maps かどうかを返す。"""
        tab_index = self._source_tabs.currentIndex() if index is None else index
        return tab_index == self._source_tab_maps_idx

    def _sync_active_table_state(self) -> None:
        """現在アクティブなテーブルの entries/filter 状態を各タブ用バッファへ戻す。"""
        if self._table is self._maps_table:
            self._maps_all_entries = self._all_entries
            self._maps_filtered = self._filtered
        else:
            self._snapshot_all_entries = self._all_entries
            self._snapshot_filtered = self._filtered

    def _update_count_label(self) -> None:
        """一覧の件数を表示する。PPv3 が未取得の ScoreSaber の一覧では、その旨を添える。"""
        count = len(self._filtered)
        english, japanese = f"{count:,} maps", f"{count:,} マップ"
        tip_en = tip_ja = ""
        if (
            self._rb_ss.isChecked()
            and self._snapshot_loaded_source_key == "ss"
            and self._snapshot_pp_mode == ss_realm.PPV3
            and ss_realm.ppv3_cache_missing(_CACHE_DIR, self._steam_id)
        ):
            english += " (PPv3 not fetched)"
            japanese += "（PPv3 は未取得）"
            tip_en = "Take a snapshot to fetch the ScoreSaber PPv3 data."
            tip_ja = "スナップショットを取得すると、ScoreSaber PPv3 のデータを取得します。"
        set_text(self._count_label, english, japanese)
        set_tooltip(self._count_label, tip_en, tip_ja)

    def _activate_table_for_tab(self, index: Optional[int] = None) -> None:
        """指定タブに対応するテーブルと状態バッファをアクティブ化する。"""
        if self._is_maps_tab(index):
            self._table = self._maps_table
            self._all_entries = self._maps_all_entries
            self._filtered = self._maps_filtered
            self._table_stack.setCurrentWidget(self._maps_table)
            self._show_last_load_text(self._maps_last_load_text)
        else:
            self._table = self._snapshot_table
            self._all_entries = self._snapshot_all_entries
            self._filtered = self._snapshot_filtered
            self._table_stack.setCurrentWidget(self._snapshot_table)
            self._show_last_load_text(self._snapshot_last_load_text)
        if not self._is_maps_tab(index) and self._snapshot_refilter_needed:
            self._apply_filter()
        elif self._table.rowCount() != len(self._filtered):
            self._refresh_table(self._filtered)
        self._update_columns_status()
        # 隠れている間に作り直された表は、見えている行のセルウィジェットがまだ無い
        self._schedule_hydrate(self._table)
        self._update_count_label()
        self._update_sort_label()
        self._update_selection_status()
        self._update_beatsaver_cache_status()
        self._update_bl_mapper_cache_status()
        self._update_preview_from_selection()

    def _current_tab_sort_mode(self) -> str:
        """現在タブに対応する保存済み sort_mode を返す。"""
        return self._maps_sort_mode if self._is_maps_tab() else self._snapshot_sort_mode

    def _set_current_tab_sort_mode(self, sort_mode: str) -> None:
        """現在タブ側の保存用 sort_mode を更新する。"""
        # ★の増減の並びは時期を選んでいる間だけのものなので保存しない（解除すると保存済みの並びに戻す）。
        # タブやソースを切り替えても保てるように、タブごとにメモリに持つ
        screen = "maps" if self._is_maps_tab() else "snapshot"
        if sort_mode.startswith("reweight_"):
            self._star_delta_sorts[screen] = sort_mode
            return
        self._star_delta_sorts.pop(screen, None)
        if self._is_maps_tab():
            self._maps_sort_mode = sort_mode
        else:
            self._snapshot_sort_mode = sort_mode

    def _apply_saved_sort_for_current_tab(self) -> None:
        """現在タブに保存されているソート状態をヘッダへ反映する。"""
        mode = self._current_tab_sort_mode()
        screen = "maps" if self._is_maps_tab() else "snapshot"
        service = self._column_service(screen)
        sort_col, sort_order = _sort_indicator_from_mode(mode, service)
        delta_sort = self._star_delta_sorts.get("maps" if self._is_maps_tab() else "snapshot")
        if delta_sort and self._reweight_period():
            sort_col = _STAR_DELTA_COL
            sort_order = (Qt.SortOrder.DescendingOrder if delta_sort == "reweight_desc"
                          else Qt.SortOrder.AscendingOrder)
        self._table.horizontalHeader().setSortIndicator(sort_col, sort_order)
        self._update_sort_label()

    def _reset_beatsaver_cache_status(self) -> None:
        """BeatSaver metadata 取得キューと進捗表示用状態を初期化する。"""
        self._beatsaver_meta_pending_hashes.clear()
        self._beatsaver_meta_pending_set.clear()
        self._beatsaver_meta_pending_seed_map.clear()
        self._chart_timer.stop()
        self._chart_pending.clear()
        # 読み込み中の要求は完了通知まで保持し、新しい一覧と重複させない。
        self._beatsaver_meta_total_hashes.clear()
        self._beatsaver_meta_total_hashes.update(self._beatsaver_meta_inflight_hashes)
        self._beatsaver_meta_completed_hashes.clear()
        self._beatsaver_meta_active_hash = ""
        self._update_beatsaver_cache_status()

    def _update_beatsaver_cache_status(self, error_text: str = "") -> None:
        """BeatSaver metadata キャッシュ更新の進捗テキストを更新する。"""
        total = len(self._beatsaver_meta_total_hashes)
        done = len(self._beatsaver_meta_completed_hashes)
        inflight = len(self._beatsaver_meta_inflight_hashes)
        pending = len(self._beatsaver_meta_pending_set) + len(self._chart_pending)
        if error_text:
            set_text(self._beatsaver_cache_status_label, f"BeatSaver cache: {error_text}", f"BeatSaver キャッシュ: {error_text}")
            return
        if total <= 0:
            set_text(self._beatsaver_cache_status_label, "BeatSaver cache: idle", "BeatSaver キャッシュ: 待機中")
            return
        if inflight > 0 or pending > 0:
            active_text = f", active hash: {self._beatsaver_meta_active_hash[:12]}" if self._beatsaver_meta_active_hash else ""
            set_text(
                self._beatsaver_cache_status_label,
                f"BeatSaver cache: {done}/{total} done, {inflight} active, {pending} queued{active_text}",
                f"BeatSaver キャッシュ: {done}/{total} 完了、{inflight} 取得中、{pending} 待機中{active_text}",
            )
            return
        set_text(self._beatsaver_cache_status_label, f"BeatSaver cache: {done}/{total} done", f"BeatSaver キャッシュ: {done}/{total} 完了")

    def _update_bl_mapper_cache_status(self, error_text: str = "") -> None:
        """Mapper Played cache の有無と取得日時をステータス表示へ反映する。"""
        if not hasattr(self, "_bl_mapper_cache_status_label"):
            return
        is_maps = self._is_maps_tab()
        self._bl_mapper_cache_status_label.setVisible(is_maps)
        self._btn_mapper_top.setVisible(is_maps)
        self._btn_mapper_top.setEnabled(bool(self._steam_id))
        if error_text:
            set_text(self._bl_mapper_cache_status_label, f"Mapper cache: {error_text}", f"Mapper キャッシュ: {error_text}")
            return
        if not self._steam_id:
            set_text(self._bl_mapper_cache_status_label, f"Mapper cache: {MISSING}", f"Mapper キャッシュ: {MISSING}")
            return
        cache_data = load_bl_mapper_played_cache(self._steam_id)
        if cache_data is None:
            set_text(self._bl_mapper_cache_status_label, "Mapper cache: none", "Mapper キャッシュ: なし")
            return
        fetched_at_text = _format_cache_timestamp_local(str(cache_data.get("fetched_at") or ""))
        unique_mappers = int(cache_data.get("unique_mappers") or 0)
        total_maps = int(cache_data.get("total_ranked_played_maps") or 0)
        set_text(
            self._bl_mapper_cache_status_label,
            f"Mapper cache: {fetched_at_text} / {unique_mappers:,} mappers / {total_maps:,} maps",
            f"Mapper キャッシュ: {fetched_at_text} / {unique_mappers:,} マッパー / {total_maps:,} マップ",
        )

    def _queue_beatsaver_cache_entries(
        self,
        entries: List[MapEntry],
        *,
        prioritize: bool = False,
    ) -> None:
        """不足している BeatSaver metadata 取得対象をキューへ積む。"""
        missing_hashes, seed_map = _collect_beatsaver_cache_targets(entries)
        cache = load_beatsaver_meta_cache()
        resolved_hashes: set[str] = set()
        for entry in entries:
            song_hash = (entry.song_hash or "").upper()
            if not song_hash:
                continue
            cache_entry = cache.get(song_hash)
            if _has_full_beatsaver_meta(cache_entry) or bool(entry.beatsaver_cover_url or entry.beatsaver_description):
                resolved_hashes.add(song_hash)
        resolved_hashes -= {
            (entry.song_hash or "").upper()
            for entry in entries
            if _needs_beatsaver_duration(entry, cache.get((entry.song_hash or "").upper()))
        }
        added = False
        chart_pending = getattr(self, "_chart_pending", {})
        for song_hash in dict.fromkeys([*missing_hashes, *seed_map]):
            self._beatsaver_meta_total_hashes.add(song_hash)
            if song_hash in chart_pending:
                if prioritize:
                    chart_pending.move_to_end(song_hash, last=False)
                continue
            if song_hash in resolved_hashes:
                self._beatsaver_meta_completed_hashes.add(song_hash)
            # 取得を終えた曲は、該当なしや通信失敗の場合も、一覧を再度読み込むまで予約しない。
            if song_hash in self._beatsaver_meta_completed_hashes:
                continue
            if song_hash in self._beatsaver_meta_pending_set or song_hash in self._beatsaver_meta_inflight_hashes:
                continue
            if prioritize:
                self._beatsaver_meta_pending_hashes.insert(0, song_hash)
            else:
                self._beatsaver_meta_pending_hashes.append(song_hash)
            self._beatsaver_meta_pending_set.add(song_hash)
            added = True
        for song_hash, key in seed_map.items():
            if song_hash not in self._beatsaver_meta_pending_seed_map:
                self._beatsaver_meta_pending_seed_map[song_hash] = key
        if added or seed_map:
            self._update_beatsaver_cache_status()
            self._start_next_beatsaver_meta_batch()

    def _visible_first_entries(self) -> List[MapEntry]:
        """画面内で見えている行を優先した metadata 取得順リストを返す。"""
        if not self._filtered or self._table.rowCount() <= 0:
            return list(self._filtered)
        first_row = self._table.rowAt(0)
        if first_row < 0:
            first_row = 0
        last_row = self._table.rowAt(max(0, self._table.viewport().height() - 1))
        if last_row < first_row:
            last_row = min(self._table.rowCount() - 1, first_row + 12)

        ordered: List[MapEntry] = []
        seen_ids: set[int] = set()
        for row in range(first_row, min(last_row + 1, self._table.rowCount())):
            item = self._table.item(row, _COL_SONG)
            if item is None:
                continue
            entry = item.data(Qt.ItemDataRole.UserRole)
            if isinstance(entry, MapEntry):
                ordered.append(entry)
                seen_ids.add(id(entry))
        for entry in self._filtered:
            if id(entry) in seen_ids:
                continue
            ordered.append(entry)
        return ordered

    def _queue_beatsaver_cache_for_shown_columns(self, key: str, entries: List[MapEntry]) -> None:
        """BeatSaver の列を選択している一覧は、読み込み直さなくても metadata の取得を予約する。"""
        if {_COL_BS_RATE, _COL_BS_UPVOTES, _COL_BS_DOWNVOTES} & set(self._visible_columns.get(self._column_key(key), ())):
            self._queue_beatsaver_cache_entries(entries)

    def _queue_beatsaver_cache_for_current_entries(self) -> None:
        """現在表示中の entries を対象に BeatSaver metadata 取得を予約する。"""
        if not self._filtered:
            return
        self._queue_beatsaver_cache_entries(self._visible_first_entries())

    def _clear_chart_queue(self) -> None:
        if self._chart_pending:
            self._beatsaver_meta_total_hashes.difference_update(self._chart_pending)
            self._chart_pending.clear()
            self._update_beatsaver_cache_status()

    def _refresh_chart_cells(self, hashes: set[str]) -> None:
        for table in (self._snapshot_table, self._maps_table):
            sorting = table.isSortingEnabled()
            table.setSortingEnabled(False)
            try:
                for row in range(table.rowCount()):
                    item = table.item(row, _COL_SONG)
                    entry = item.data(Qt.ItemDataRole.UserRole) if item else None
                    if isinstance(entry, MapEntry) and (entry.song_hash or "").upper() in hashes:
                        self._populate_metrics(table, row, entry)
            finally:
                table.setSortingEnabled(sorting)

    def _queue_missing_charts(self) -> None:
        """保存済みのサービス列とフィルタを反映してから、表示中の譜面だけを補う。"""
        if not self.isVisible():
            return
        if self._beatsaver_meta_pending_hashes:
            self._start_next_beatsaver_meta_batch()
        if self._table_render_active or not self._filtered:
            return
        if not self._is_maps_tab() and (self._snapshot_columns_pending or self._snapshot_refresh_mode is not None):
            return
        if all(self._table.isColumnHidden(_METRIC_COLUMNS[k]) for k in ("njs", "nps")):
            return
        cache = load_beatsaver_meta_cache()
        entries = self._visible_first_entries()
        changed = set()
        for entry in entries:
            key = (entry.song_hash or "").upper()
            before = entry.njs, entry.nps
            _apply_chart_metrics(entry, cache.get(key, {}))
            if before != (entry.njs, entry.nps):
                changed.add(key)
        if changed:
            self._refresh_chart_cells(changed)
        pending = _missing_chart_hashes(entries, cache)
        for key in self._beatsaver_meta_pending_set | self._beatsaver_meta_inflight_hashes | self._chart_attempted:
            pending.pop(key, None)
        self._beatsaver_meta_total_hashes.difference_update(self._chart_pending)
        self._chart_pending = pending
        self._beatsaver_meta_total_hashes.update(pending)
        self._beatsaver_meta_completed_hashes.difference_update(pending)
        self._start_next_beatsaver_meta_batch()

    def _start_next_beatsaver_meta_batch(self) -> None:
        """BeatSaver metadata 取得キューの次バッチをバックグラウンド開始する。"""
        if self._beatsaver_meta_inflight_hashes or not self.isVisible():
            self._update_beatsaver_cache_status()
            return
        batch_hashes: List[str] = []
        # BeatSaver の /maps/hash は一度に 50 件まで受け付ける。1 件ずつだと 1 件ごとにリクエストと
        # キャッシュ（十数 MB）の書き直しが起きていた。表示の進み具合も見えるよう 20 件ずつにする。
        while self._beatsaver_meta_pending_hashes and len(batch_hashes) < 20:
            song_hash = self._beatsaver_meta_pending_hashes.pop(0)
            self._beatsaver_meta_pending_set.discard(song_hash)
            if song_hash in self._beatsaver_meta_inflight_hashes:
                continue
            batch_hashes.append(song_hash)
        chart_hashes = set()
        while self._chart_pending and len(batch_hashes) < 20:
            key, _ = self._chart_pending.popitem(last=False)
            if key not in batch_hashes:
                chart_hashes.add(key)
                batch_hashes.append(key)
        if not batch_hashes:
            self._update_beatsaver_cache_status()
            return
        self._chart_active = chart_hashes
        self._chart_attempted.update(chart_hashes)
        self._beatsaver_meta_inflight_hashes = set(batch_hashes)
        self._beatsaver_meta_active_hash = batch_hashes[0]
        self._update_beatsaver_cache_status()
        seed_map = {
            song_hash: self._beatsaver_meta_pending_seed_map.get(song_hash, "")
            for song_hash in batch_hashes
            if self._beatsaver_meta_pending_seed_map.get(song_hash)
        }

        def _task() -> None:
            try:
                update_beatsaver_meta_cache(batch_hashes, seed_map=seed_map, chart_hashes=chart_hashes)
                self._beatsaver_meta_signals.finished.emit(batch_hashes)
            except Exception as exc:  # noqa: BLE001
                self._beatsaver_meta_signals.error.emit(str(exc))

        worker = threading.Thread(target=_task, daemon=True)
        gc_pause.pause_while(worker.is_alive)
        worker.start()

    def _on_beatsaver_meta_batch_finished(self, hashes: List[str]) -> None:
        """BeatSaver metadata 取得完了後に entries と UI を更新する。"""
        cache = load_beatsaver_meta_cache()
        changed_hashes = {str(song_hash).upper() for song_hash in hashes}
        self._beatsaver_meta_inflight_hashes.clear()
        self._beatsaver_meta_active_hash = ""
        self._beatsaver_meta_completed_hashes.update(changed_hashes)
        for key in changed_hashes:
            self._chart_pending.pop(key, None)
        for dataset in (self._snapshot_all_entries, self._maps_all_entries):
            for entry in dataset:
                song_hash = (entry.song_hash or "").upper()
                if song_hash in changed_hashes:
                    _apply_beatsaver_meta(entry, cache.get(song_hash))
        for song_hash in changed_hashes:
            self._beatsaver_meta_pending_seed_map.pop(song_hash, None)
        selected_entry = self._selected_entry()
        if changed_hashes == self._chart_active:
            self._refresh_chart_cells(changed_hashes)
        else:
            self._refresh_rows_for_hashes(changed_hashes)
        self._update_beatsaver_cache_status()
        if selected_entry is not None and (selected_entry.song_hash or "").upper() in changed_hashes:
            self._update_preview_from_selection()
        if any(cache.get(key, {}).get("beatsaver_lookup_failed") for key in changed_hashes):
            self._clear_chart_queue()
        self._start_next_beatsaver_meta_batch()

    def _on_beatsaver_meta_batch_error(self, _msg: str) -> None:
        """BeatSaver metadata 取得失敗時に状態を巻き戻して次回再試行へ進める。"""
        # 失敗した分をキューの後ろに戻す（同じ譜面は 1 回まで。何度も失敗する譜面で止まらないように）
        retried = getattr(self, "_beatsaver_meta_retried", None)
        if retried is None:
            retried = set()
            self._beatsaver_meta_retried = retried
        for song_hash in list(self._beatsaver_meta_inflight_hashes):
            if song_hash in self._chart_active:
                self._beatsaver_meta_completed_hashes.add(song_hash)
                continue
            if song_hash in retried or song_hash in self._beatsaver_meta_pending_set:
                continue
            retried.add(song_hash)
            self._beatsaver_meta_pending_hashes.append(song_hash)
            self._beatsaver_meta_pending_set.add(song_hash)
        self._beatsaver_meta_inflight_hashes.clear()
        self._beatsaver_meta_active_hash = ""
        self._update_beatsaver_cache_status("retrying after error")
        self._start_next_beatsaver_meta_batch()

    def _on_default_layout(self) -> None:
        """ウィンドウサイズ・分割位置・行高を既定値に戻す。"""
        if self.isMaximized() or self.isFullScreen():
            # 最大化のままだと、解除したときの大きさが作業領域に収まらないので先に戻す
            self.showNormal()
        self.resize(*self._DEFAULT_WINDOW_SIZE)
        # 既定の高さでも、タイトルバーを含めてタスクバーの上に収まるようにする
        self._fit_window_to_screen()
        self._splitter.setSizes(list(self._DEFAULT_SPLITTER_SIZES))
        self._apply_default_right_splitter_sizes()
        self._row_height = 34
        self._apply_row_height(refresh_table=True)
        self._apply_default_column_widths()
        self._save_window_state()

        # ウィンドウの大きさの変更が反映された後の高さで、右側の分割を取り直して保存する
        def _reapply() -> None:
            self._apply_default_right_splitter_sizes()
            self._save_window_state()

        QTimer.singleShot(0, _reapply)

    # 既定のウィンドウの大きさ（タイトルバー・枠を除く）。作業領域に入らないときは縮める
    _DEFAULT_WINDOW_SIZE = (1643, 880)
    # 既定の左右の分割（一覧 / 譜面詳細・Batch）。右の Batch の一覧に横スクロールが出ない幅
    _DEFAULT_SPLITTER_SIZES = (1297, 333)
    # 右側の Batch 出力とクイックプリセットに分ける高さの比
    _DEFAULT_RIGHT_LOWER_RATIO = (280, 220)
    # 枠がまだ付いていない（表示前）ときに見込む Windows の枠の大きさ（左右計・上下計）
    _FALLBACK_FRAME_EXTRA = (16, 40)
    # 枠の大きさの丸めの誤差に見込む論理ピクセル
    _FRAME_ROUNDING_ALLOWANCE = 2

    def _fit_window_to_screen(self) -> None:
        """ウィンドウをタイトルバー・枠を含めて画面の作業領域（タスクバーを除く範囲）に収める。

        大きさは作業領域より大きいときだけ縮め、最小の大きさは下回らない。
        はみ出した位置は作業領域の中へ戻す。
        """
        if self.isMaximized() or self.isFullScreen():
            return
        screen = self.screen() or QApplication.primaryScreen()
        if screen is None:
            return
        avail = screen.availableGeometry()
        frame = self.frameGeometry()
        geo = self.geometry()
        extra_w = frame.width() - geo.width()
        extra_h = frame.height() - geo.height()
        if extra_h <= 0:
            extra_w, extra_h = self._FALLBACK_FRAME_EXTRA
        # 125% や 150% では枠の大きさが論理ピクセルに丸められて小さく出るので、少し余分に見込む
        extra_w += self._FRAME_ROUNDING_ALLOWANCE
        extra_h += self._FRAME_ROUNDING_ALLOWANCE
        width = min(self.width(), max(self.minimumWidth(), avail.width() - extra_w))
        height = min(self.height(), max(self.minimumHeight(), avail.height() - extra_h))
        if (width, height) != (self.width(), self.height()):
            self.resize(width, height)
        frame_w = width + extra_w
        frame_h = height + extra_h
        x = max(avail.left(), min(frame.left(), avail.left() + avail.width() - frame_w))
        y = max(avail.top(), min(frame.top(), avail.top() + avail.height() - frame_h))
        if (x, y) != (frame.left(), frame.top()):
            self.move(x, y)

    def _preview_reweights_extra(self) -> int:
        """リウェイトの欄が出ている間だけ、譜面詳細の最小の高さに加わっている分。

        分割はこの分を自動で広げ、欄が消えると元に戻す。既定値・保存値には含めない。
        """
        if self._preview_reweights.isHidden():
            return 0
        return self._preview_reweights.height() + self._preview_pane.layout().spacing()

    def _default_right_splitter_sizes(self) -> List[int]:
        """右側の分割の既定値。譜面詳細は中身に要る高さだけにし、残りを Batch とプリセットに分ける。"""
        preview = self._preview_pane.minimumSizeHint().height() - self._preview_reweights_extra()
        upper, lower = self._DEFAULT_RIGHT_LOWER_RATIO
        total = sum(self._right_splitter.sizes())
        rest = total - preview
        if total <= 0 or rest < upper + lower:
            return [preview, upper, lower]
        batch = rest * upper // (upper + lower)
        return [preview, batch, rest - batch]

    def _apply_default_right_splitter_sizes(self) -> None:
        """右側の分割を既定値にする。"""
        self._right_splitter.setSizes(self._default_right_splitter_sizes())

    # 既定の列幅（cache/playlist_window.json の実測値。0 は既定で非表示の列と、文字幅から決める NJS・NPS・BPM）。
    # Snapshot は既定のウィンドウの大きさで、BPM まで横スクロールなしで収まる幅にする。
    # 右端付近のわずかな差ではみ出すため、同じ項目の列幅はサービス間で揃える。
    _DEFAULT_SNAPSHOT_COLUMN_WIDTHS = [
        52, 34, 210, _BUTTON_COLUMN_WIDTH, 0, 0, 78, 42, 26, 42,
        110, 60, 52, 64, 52,  # ScoreSaber
        110, 60, 52, 64, 52, 0,  # BeatLeader
        0, 0, 0, 0, 0, 0,
        110, 70, 58, 64, 52, 60,  # AccSaber
        0, 0, 0, 46, 45, 120, 96, 0, 0, 0,
        56, 56, 56,  # Miss（アイコンと並べ替えの矢印を含めて見出しが切れない幅）
        0, 0, 0,  # NJS・NPS・BPM
        46, 46,  # ScoreSaber・BeatLeader の FC
    ]
    _DEFAULT_MAPS_COLUMN_WIDTHS = [
        52, 34, 236, _BUTTON_COLUMN_WIDTH, _BUTTON_COLUMN_WIDTH, _BUTTON_COLUMN_WIDTH, 112, 42, 26, 42, 0, 0, 0, 0, 0, 0, 0, 0, 0, 0, 0, 0,
        0, 0, 0, 0, 0, 0, 0, 0, 0, 0, 0, 97, 32, 32, 0, 0, 120, 120, 54, 106, 32,
    ]

    def _apply_default_column_widths(self) -> None:
        """既定の列幅を Snapshot / Maps テーブルへ適用する（0 の非表示列はスキップ）。"""
        self._apply_default_snapshot_widths()
        self._apply_column_widths(self._maps_table, self._DEFAULT_MAPS_COLUMN_WIDTHS)

    def _apply_default_snapshot_widths(self) -> None:
        """Snapshot の一覧の列幅を既定値にする。カバーは現在の行高に合わせる。"""
        table = self._snapshot_table
        self._apply_column_widths(table, self._DEFAULT_SNAPSHOT_COLUMN_WIDTHS)
        self._apply_default_metric_widths(table)
        table._saved_widths[_COL_COVER] = self._thumbnail_edge_size()
        table.setColumnWidth(_COL_COVER, table._saved_widths[_COL_COVER])

    @staticmethod
    def _apply_default_metric_widths(table) -> None:
        """NJS・NPS・BPM の列幅を、値と見出しの文字幅から決めた既定値にする。"""
        for field, col in _METRIC_COLUMNS.items():
            sample = "999.9" if field == "bpm" else "99.9"
            # 数値の左右余白と、見出しのソート矢印に必要な幅を確保する。
            cell_width = table.fontMetrics().horizontalAdvance(sample) + 10
            header_width = table.horizontalHeader().fontMetrics().horizontalAdvance(field.upper()) + 24
            # 非表示の間も、保存に使う幅が以前の値のまま残らないようにする
            table._saved_widths[col] = max(cell_width, header_width)
            table.setColumnWidth(col, table._saved_widths[col])

    @staticmethod
    def _column_widths(table) -> list:
        """テーブルの全列幅をリストで返す。"""
        return [table.columnWidth(i) for i in range(min(table.columnCount(), _COL_COUNT))]

    @staticmethod
    def _apply_default_column_order(table) -> None:
        """列を既定の順に並べる。"""
        PlaylistWindow._apply_column_order(table, _DEFAULT_COLUMN_ORDER)

    def _remember_column_order(self, table):
        profile = table._column_profile
        if profile is None:
            return
        order = sorted(range(_COL_COUNT), key=table.horizontalHeader().visualIndex)
        if tuple(order) == _DEFAULT_COLUMN_ORDER:
            self._column_orders.pop(profile, None)
        else:
            self._column_orders[profile] = order

    @staticmethod
    def _apply_column_order(table, order):
        header = table.horizontalHeader()
        for visual, col in enumerate(order):
            header.moveSection(header.visualIndex(col), visual)
        if not table.isColumnHidden(_STAR_DELTA_COL):
            PlaylistWindow._place_star_delta_column(table, True)

    @staticmethod
    def _place_star_delta_column(table, shown: bool) -> None:
        """★の増減の列は、表示する間は ScoreSaber の★の右、表示しない間は末尾に置く。"""
        header = table.horizontalHeader()
        source = header.visualIndex(_STAR_DELTA_COL)
        if shown:
            stars = header.visualIndex(_COL_SS_STARS)
            target = stars if source < stars else stars + 1
        else:
            target = header.count() - 1
        header.moveSection(source, target)

    @staticmethod
    def _drop_stretched_miss_width(widths):
        """Miss の列が右端だったときの保存値は余白まで伸びた幅なので、使わずに既定幅にする。"""
        if isinstance(widths, list):
            last = max((i for i, w in enumerate(widths) if w), default=-1)
            if last >= _STATS_START:
                return widths[:last] + [0] + widths[last + 1:]
        return widths

    @staticmethod
    def _migrate_column_widths(widths):
        """版の無い保存値の Memo 列が以前の既定幅なら、今の既定幅に直す。ほかの列と、ユーザーが変えた幅は残す。"""
        if isinstance(widths, list) and len(widths) in (_STATS_START, _STATS_END, _OLD_COLUMN_COUNT, _COL_COUNT) and widths[_COL_MEMO] == _OLD_MEMO_COLUMN_WIDTH:
            return widths[:_COL_MEMO] + [_BUTTON_COLUMN_WIDTH] + widths[_COL_MEMO + 1:]
        return widths

    @classmethod
    def _migrate_snapshot_default_widths(cls, widths):
        """Song と Miss の列の保存値が以前の既定幅なら、今の既定幅に直す。NJS・NPS・BPM が加わった初期表示を収めるため。"""
        if not isinstance(widths, list):
            return widths
        old = {_COL_SONG: 215, **{col: 68 for col in range(_STATS_START, _STATS_END)}}
        return [cls._DEFAULT_SNAPSHOT_COLUMN_WIDTHS[i] if len(widths) == _COL_COUNT and w == old.get(i) else w
                for i, w in enumerate(widths)]

    @staticmethod
    def _apply_column_widths(table, widths) -> None:
        """保存済みの列幅をテーブルへ適用する（列数が一致する場合のみ）。"""
        if isinstance(widths, list) and len(widths) == _STATS_START - 1:
            # Memo 列を追加する前（42 列）の保存値。Memo の位置に既定幅を補い、ほかの列幅は引き継ぐ
            widths = widths[:_COL_MEMO] + [_BUTTON_COLUMN_WIDTH] + widths[_COL_MEMO:]
        old_fc = {}
        if isinstance(widths, list) and len(widths) == 53:
            old_fc = {_FC_COLUMNS["scoresaber"]: widths[46], _FC_COLUMNS["beatleader"]: widths[51]}
        if isinstance(widths, list) and len(widths) in (47, 53):
            ss, bl = (44, 46) if len(widths) == 47 else (47, 52)
            widths = widths[:_STATS_START] + [widths[ss], widths[bl], 0]
        if not isinstance(widths, list) or len(widths) not in (_STATS_START, _STATS_END, _OLD_COLUMN_COUNT, _COL_COUNT):
            return
        for i, w in (*enumerate(widths), *old_fc.items()):
            if isinstance(w, int) and w > 0:
                if i == _COL_FC and len(widths) < _COL_COUNT:
                    for col in _FC_COLUMNS.values():
                        table._saved_widths[col] = 46 if w == 32 else w
                        table.setColumnWidth(col, table._saved_widths[col])
                else:
                    table._saved_widths[i] = w
                    table.setColumnWidth(i, w)

    @staticmethod
    def _saved_column_widths(table):
        """右端は余白を除いた幅を、非表示列は最後に表示した幅を保存する。"""
        header = table.horizontalHeader()
        header.setStretchLastSection(False)
        try:
            return [w or table._saved_widths[i] for i, w in enumerate(PlaylistWindow._column_widths(table))]
        finally:
            header.setStretchLastSection(True)

    def _save_window_state(self) -> None:
        """現在のウィンドウ状態と各タブの表示状態を保存する。"""
        try:
            payload = load_playlist_window_payload()
            payload["splitter_sizes"] = self._splitter.sizes()
            right_sizes = self._right_splitter.sizes()
            extra = self._preview_reweights_extra()
            if extra and right_sizes[0] <= self._preview_pane.minimumSizeHint().height():
                right_sizes[0] -= extra
                right_sizes[1] += extra
            payload["right_splitter_sizes"] = right_sizes
            payload["window_width"] = self.width()
            payload["window_height"] = self.height()
            payload["row_height"] = self._row_height
            payload["snapshot_column_widths"] = self._saved_column_widths(self._snapshot_table)
            payload["visible_columns"] = self._visible_columns
            payload["visible_columns_rev"] = 4
            # 表示列の配列はチェック欄の順。手動で移動した順だけを別に記録する。
            for table in (self._snapshot_table, self._maps_table):
                self._remember_column_order(table)
            payload["column_orders"] = self._column_orders
            payload.pop("maps_service", None)
            payload["column_widths_rev"] = _COLUMN_WIDTHS_REV
            payload["maps_column_widths"] = self._saved_column_widths(self._maps_table)
            payload["last_load_text_snapshot"] = self._snapshot_last_load_text
            payload["last_load_text_maps"] = self._maps_last_load_text
            payload["highest_diff_only_snapshot"] = self._highest_diff_only_snapshot
            payload["highest_diff_only_maps"] = self._highest_diff_only_maps
            payload["replay_viewer_mode"] = self._replay_viewer_mode
            snapshot_state = self._build_list_state_payload(
                self._snapshot_all_entries,
                self._snapshot_source_key,
                self._snapshot_sort_mode,
                self._snapshot_last_load_text,
            )
            if snapshot_state is not None:
                snapshot_state["pp_mode"] = self._snapshot_pp_mode
                snapshot_state["columns_pending"] = self._snapshot_columns_pending or self._snapshot_columns_failed
                payload["snapshot_state"] = snapshot_state
            else:
                payload.pop("snapshot_state", None)
            maps_state = self._build_list_state_payload(
                self._maps_all_entries,
                self._maps_source_key,
                self._maps_sort_mode,
                self._maps_last_load_text,
            )
            if maps_state is not None:
                payload["maps_state"] = maps_state
            else:
                payload.pop("maps_state", None)
            save_playlist_window_payload(payload)
        except Exception:
            pass

    def _load_window_state(self) -> None:
        """保存済みのウィンドウ状態を読み込んで復元用バッファへ展開する。"""
        data = load_playlist_window_payload()
        if not data:
            return
        orders = data.get("column_orders")
        if isinstance(orders, dict):
            self._column_orders = {
                key: order for key, order in orders.items()
                if isinstance(order, list) and all(type(c) is int for c in order)
                and sorted(order) == list(range(_COL_COUNT))
                and tuple(order) != _OLD_DEFAULT_COLUMN_ORDER
            }
        saved = data.get("visible_columns")
        rev = data.get("visible_columns_rev")
        if isinstance(saved, dict):
            for screen in ("snapshot", "maps"):
                services = ("",) if screen == "maps" else ("", *_SCORE_SERVICES)
                for service in services:
                    key = f"{screen}:{service}"
                    fc_service = service
                    cols = saved.get(key if rev in (3, 4) else screen)
                    if screen == "maps" and rev == 3 and not cols:
                        # BeatSaver の設定がない場合だけ、最後に選択したタブの列を引き継ぐ。
                        cols = saved.get(f"maps:{data.get('maps_service')}")
                        if data.get("maps_service") in _FC_COLUMNS:
                            fc_service = data["maps_service"]
                    if not isinstance(cols, list):
                        continue
                    ids = [c for c in cols if type(c) is int]
                    if rev not in (3, 4):
                        mapping = _REV2_COLUMN_MAP if rev == 2 else _OLD_COLUMN_MAP
                        ids = [mapping.get(c, c if c < _STATS_START else -1) for c in ids]
                    if rev != 4 and _COL_FC in ids:
                        targets = [_FC_COLUMNS[fc_service]] if fc_service else [_FC_COLUMNS["scoresaber"], _FC_COLUMNS["beatleader"]]
                        ids = [n for c in ids for n in (targets if c == _COL_FC else [c])]
                    if screen == "maps":
                        ids = [_COL_BL_MAPS_PLAYED if c == _COL_BL_PLAYED else c for c in ids]
                    choices = self._column_choices(screen, service)
                    valid = list(dict.fromkeys(c for c in ids if c in choices))
                    if valid:
                        self._visible_columns[key] = valid
        w = data.get("window_width")
        h = data.get("window_height")
        row_height = data.get("row_height")
        last_load_text_snapshot = data.get("last_load_text_snapshot")
        last_load_text_maps = data.get("last_load_text_maps")
        highest_diff_only_snapshot = data.get("highest_diff_only_snapshot")
        highest_diff_only_maps = data.get("highest_diff_only_maps")
        if isinstance(w, int) and isinstance(h, int) and w > 200 and h > 200:
            self.resize(w, h)
        sizes = data.get("splitter_sizes")
        if isinstance(sizes, list) and len(sizes) == 2:
            self._splitter.setSizes(sizes)
        right_sizes = data.get("right_splitter_sizes")
        if isinstance(right_sizes, list) and len(right_sizes) == 3:
            self._right_splitter.setSizes([int(s) for s in right_sizes])
            self._right_sizes_restored = True
        for table, key in (
            (self._snapshot_table, "snapshot_column_widths"),
            (self._maps_table, "maps_column_widths"),
        ):
            table._column_profile = None
            widths = data.get(key)
            if "column_widths_rev" not in data:
                widths = self._migrate_column_widths(widths)
            if data.get("column_widths_rev") in (None, 1):
                widths = self._drop_stretched_miss_width(widths)
            if table is self._snapshot_table and data.get("column_widths_rev") in (None, 1, 2):
                widths = self._migrate_snapshot_default_widths(widths)
            self._apply_column_widths(table, widths)
        if isinstance(row_height, int):
            self._row_height = max(18, min(row_height, 64))
            self._apply_row_height(refresh_table=False)
        if isinstance(last_load_text_snapshot, str) and last_load_text_snapshot.strip():
            self._snapshot_last_load_text = last_load_text_snapshot
        if isinstance(last_load_text_maps, str) and last_load_text_maps.strip():
            self._maps_last_load_text = last_load_text_maps
        if isinstance(highest_diff_only_snapshot, bool):
            self._highest_diff_only_snapshot = highest_diff_only_snapshot
        if isinstance(highest_diff_only_maps, bool):
            self._highest_diff_only_maps = highest_diff_only_maps
        replay_viewer_mode = data.get("replay_viewer_mode")
        if isinstance(replay_viewer_mode, str) and replay_viewer_mode in self._replay_buttons:
            self._replay_viewer_mode = replay_viewer_mode
            self._replay_buttons[replay_viewer_mode].setChecked(True)
        snapshot_state = data.get("snapshot_state")
        if isinstance(snapshot_state, dict):
            self._restored_snapshot_state = snapshot_state
        maps_state = data.get("maps_state")
        if isinstance(maps_state, dict):
            self._restored_maps_state = maps_state

    def _highest_diff_only_default_for_tab(self, index: Optional[int] = None) -> bool:
        """タブごとの Highest diff only の既定値を返す。"""
        tab_index = self._source_tabs.currentIndex() if index is None else index
        return tab_index == self._source_tab_maps_idx

    def _highest_diff_only_value_for_tab(self, index: Optional[int] = None) -> bool:
        """タブごとに保持している Highest diff only の現在値を返す。"""
        tab_index = self._source_tabs.currentIndex() if index is None else index
        return self._highest_diff_only_maps if tab_index == self._source_tab_maps_idx else self._highest_diff_only_snapshot

    def _set_highest_diff_only_for_tab(self, checked: bool, index: Optional[int] = None) -> None:
        """タブごとの Highest diff only 状態を保存する。"""
        tab_index = self._source_tabs.currentIndex() if index is None else index
        if tab_index == self._source_tab_maps_idx:
            self._highest_diff_only_maps = checked
        else:
            self._highest_diff_only_snapshot = checked

    def _apply_highest_diff_only_for_current_tab(self) -> None:
        """現在タブの Highest diff only 状態をチェックボックスへ反映する。"""
        checked = self._highest_diff_only_value_for_tab()
        self._cb_top_diff_only.blockSignals(True)
        self._cb_top_diff_only.setChecked(checked)
        self._cb_top_diff_only.blockSignals(False)

    def _on_top_diff_only_toggled(self, checked: bool) -> None:
        """Highest diff only 切替時に保存値を更新して再フィルタする。"""
        self._set_highest_diff_only_for_tab(checked)
        self._apply_filter()

    def _current_source_key(self) -> str:
        """現在選択中のソースを内部キー文字列で返す。"""
        if self._rb_ss.isChecked():
            return "ss"
        if self._rb_bl.isChecked():
            return "bl"
        if self._rb_acc_rl.isChecked():
            return "acc_rl"
        if self._rb_bs.isChecked():
            return "bs"
        if self._rb_open.isChecked():
            return "open"
        return "ss"

    def _current_bs_date_mode(self) -> str:
        """BeatSaver 日付条件 UI の現在モードを返す。"""
        if self._bs_from_label.isChecked():
            return "dates"
        if self._bs_all_label.isChecked():
            return "none"
        return "days"

    def _apply_bs_date_mode_ui(self) -> None:
        """BeatSaver 日付モードに応じて日数入力と日付入力の有効状態を切り替える。"""
        mode = self._current_bs_date_mode()
        use_days = (mode == "days")
        use_dates = (mode == "dates")
        self._bs_days.setEnabled(use_days)
        self._bs_from_date.setEnabled(use_dates)
        self._bs_to_label.setEnabled(use_dates)
        self._bs_to_date.setEnabled(use_dates)
        self._bs_to_latest_btn.setEnabled(use_dates)
        if use_days:
            self._sync_bs_dates_from_days()

    def _on_bs_date_mode_toggled(self, _checked: bool) -> None:
        """BeatSaver 日付モード切替時に関連 UI を更新する。"""
        self._apply_bs_date_mode_ui()

    def _sync_bs_dates_from_days(self, _value: int = 0) -> None:
        """Last N days 入力から From/To 日付ピッカーを同期更新する。"""
        if self._bs_date_sync or self._current_bs_date_mode() not in ("days",):
            return
        self._bs_date_sync = True
        try:
            to_date = QDate.currentDate()
            self._bs_to_date.setDate(to_date)
            self._bs_from_date.setDate(to_date.addDays(-(max(1, self._bs_days.value()) - 1)))
        finally:
            self._bs_date_sync = False

    def _sync_bs_days_from_dates(self, _date: QDate) -> None:
        """From/To 日付ピッカーから日数スピンボックスを逆算して更新する。"""
        if self._bs_date_sync or self._current_bs_date_mode() != "dates":
            return
        self._bs_date_sync = True
        try:
            from_date = self._bs_from_date.date()
            to_date = self._bs_to_date.date()
            if from_date > to_date:
                if self.sender() is self._bs_from_date:
                    self._bs_to_date.setDate(from_date)
                    to_date = from_date
                else:
                    self._bs_from_date.setDate(to_date)
                    from_date = to_date
            self._bs_days.setValue(max(1, from_date.daysTo(to_date) + 1))
        finally:
            self._bs_date_sync = False

    def _set_bs_to_latest(self) -> None:
        """BeatSaver To 日付を今日へ合わせて日数表示も同期する。"""
        if self._current_bs_date_mode() != "dates":
            return
        self._bs_to_date.setDate(QDate.currentDate())
        self._sync_bs_days_from_dates(self._bs_to_date.date())

    def _playlist_table_stylesheet(self) -> str:
        """一覧テーブルへ適用する共通スタイルシートを返す。"""
        return table_stylesheet()

    def _source_tabs_stylesheet(self) -> str:
        """Snapshot / Maps タブに適用するテーマ別スタイルシートを返す。"""
        if is_crystal() and is_dark():
            return (
                "QTabWidget::pane { border: 0; margin: 0; padding: 0; }"
                "QTabBar::tab { background: qlineargradient(x1:0, y1:0, x2:0, y2:1,"
                " stop:0 #1b3c66, stop:1 #10284a); color: #bcd6ee; border: 1px solid #2c5f92;"
                " border-bottom: 0; border-top-left-radius: 4px; border-top-right-radius: 4px;"
                " padding: 6px 14px; margin-right: 2px; }"
                "QTabBar::tab:hover { background: #1f4f80; color: #ffffff; border-color: #8fe6ff; }"
                "QTabBar::tab:selected { background: qlineargradient(x1:0, y1:0, x2:0, y2:1,"
                " stop:0 #3fb6d8, stop:1 #1c6a9a); color: #ffffff; border-color: #9cf2ff; font-weight: 600; }"
            )
        if is_crystal():
            return (
                "QTabWidget::pane { border: 0; margin: 0; padding: 0; }"
                "QTabBar::tab { background: qlineargradient(x1:0, y1:0, x2:0, y2:1,"
                " stop:0 #ffffff, stop:1 #e2f1f9); color: #35587e; border: 1px solid #a9d3e8;"
                " border-bottom: 0; border-top-left-radius: 4px; border-top-right-radius: 4px;"
                " padding: 6px 14px; margin-right: 2px; }"
                "QTabBar::tab:hover { background: #eef9fd; color: #0b1f45; border-color: #8a7cd8; }"
                "QTabBar::tab:selected { background: qlineargradient(x1:0, y1:0, x2:0, y2:1,"
                " stop:0 #ffffff, stop:0.48 #d8f2fa, stop:0.52 #b6e3f3, stop:1 #c8c0f2); color: #0b1f45;"
                " border-color: #5fb0d4; font-weight: 600; }"
            )
        if is_dark():
            return (
                "QTabWidget::pane { border: 0; margin: 0; padding: 0; }"
                "QTabBar::tab { background: #2b2b2b; color: #d8d8d8; border: 1px solid #4d4d4d;"
                " border-bottom: 0; border-top-left-radius: 4px; border-top-right-radius: 4px;"
                " padding: 6px 14px; margin-right: 2px; }"
                "QTabBar::tab:hover { background: #365c7c; color: #ffffff; }"
                "QTabBar::tab:selected { background: #1976d2; color: #ffffff; font-weight: 600; }"
            )
        return (
            "QTabWidget::pane { border: 0; margin: 0; padding: 0; }"
            "QTabBar::tab { background: #f1f5f9; color: #334155; border: 1px solid #cbd5e1;"
            " border-bottom: 0; border-top-left-radius: 4px; border-top-right-radius: 4px;"
            " padding: 6px 14px; margin-right: 2px; }"
            "QTabBar::tab:hover { background: #dbeafe; color: #1d4ed8; }"
            "QTabBar::tab:selected { background: #93c5fd; color: #0f172a; font-weight: 600; }"
        )

    def _set_bs_rating_value(self, value: int) -> None:
        """BeatSaver Rating の source/filter 両 UI を同じ値へ同期する。"""
        value = max(0, min(100, int(value)))
        if self._bs_rating_sync:
            return
        self._bs_rating_sync = True
        try:
            self._bs_min_rating.setValue(value)
            self._bs_rating_value_label.setValue(value)
            self._bs_filter_min_rating.setValue(value)
            self._bs_filter_rating_value_label.setValue(value)
        finally:
            self._bs_rating_sync = False
        if hasattr(self, "_search_edit"):
            self._apply_filter()

    def _set_bs_votes_value(self, value: int) -> None:
        """BeatSaver Votes の source/filter 両 UI を同じ値へ同期する。"""
        value = max(0, min(1000, int(value)))
        if self._bs_votes_sync:
            return
        self._bs_votes_sync = True
        try:
            self._bs_min_votes.setValue(value)
            self._bs_votes_value_label.setValue(value)
            self._bs_filter_min_votes.setValue(value)
            self._bs_filter_votes_value_label.setValue(value)
        finally:
            self._bs_votes_sync = False
        if hasattr(self, "_search_edit"):
            self._apply_filter()

    def _apply_preview_menu_theme(self, menu: QMenu) -> None:
        """プレビュー右クリックメニューへ現在テーマに合った配色を適用する。"""
        if is_crystal() and is_dark():
            menu.setStyleSheet(
                "QMenu { background: #0c1f3c; color: #dcf4ff; border: 1px solid #3f86b8; }"
                "QMenu::item { background: #0c1f3c; color: #dcf4ff; padding: 6px 24px 6px 24px; }"
                "QMenu::item:selected { background: #1c5c8c; color: #ffffff; }"
                "QMenu::item:disabled { color: #5a7290; }"
                "QMenu::separator { height: 1px; background: #2c5f92; margin: 4px 8px; }"
            )
            return
        if is_crystal():
            menu.setStyleSheet(
                "QMenu { background: #fbfeff; color: #13294f; border: 1px solid #7fc4dc; }"
                "QMenu::item { background: #fbfeff; color: #13294f; padding: 6px 24px 6px 24px; }"
                "QMenu::item:selected { background: #d6eef8; color: #0b1f45; }"
                "QMenu::item:disabled { color: #9aaec2; }"
                "QMenu::separator { height: 1px; background: #c3dced; margin: 4px 8px; }"
            )
            return
        if is_dark():
            menu.setStyleSheet(
                "QMenu { background: #2b2b2b; color: #f3f4f6; border: 1px solid #5f6368; }"
                "QMenu::item { background: #2b2b2b; color: #f3f4f6; padding: 6px 24px 6px 24px; }"
                "QMenu::item:selected { background: #365c7c; color: #ffffff; }"
                "QMenu::separator { height: 1px; background: #4b5563; margin: 4px 8px; }"
            )
            return
        menu.setStyleSheet(
            "QMenu { background: #ffffff; color: #111111; border: 1px solid #cfcfcf; }"
            "QMenu::item { background: #ffffff; color: #111111; padding: 6px 24px 6px 24px; }"
            "QMenu::item:selected { background: #dbeafe; color: #111111; }"
            "QMenu::separator { height: 1px; background: #dddddd; margin: 4px 8px; }"
        )

    def _apply_preview_meta_frame_theme(self) -> None:
        """プレビューパネル外枠と本文欄にテーマ別スタイルを適用する。"""
        if is_dark() or is_crystal():
            if is_crystal():
                pane_border, pane_bg = ("#3f86b8", "#0c1e3a") if is_dark() else ("#8fcbe0", "#fbfeff")
            else:
                pane_border, pane_bg = "#5f6368", "#262626"
            self._preview_pane.setStyleSheet(
                "#previewPane {"
                f" border: 1px solid {pane_border};"
                " border-radius: 4px;"
                f" background-color: {pane_bg};"
                "}"
            )
            self._preview_text_col.setStyleSheet("QWidget { border: none; background: transparent; }")
            self._preview_meta_text.setStyleSheet(
                "QTextBrowser {"
                " border: none;"
                " background-color: transparent;"
                " padding: 0px;"
                "}"
            )
        else:
            self._preview_pane.setStyleSheet(
                "#previewPane {"
                " border: 1px solid #9fb5c7;"
                " border-radius: 4px;"
                " background-color: #ffffff;"
                "}"
            )
            self._preview_text_col.setStyleSheet("QWidget { border: none; background: transparent; }")
            self._preview_meta_text.setStyleSheet(
                "QTextBrowser {"
                " border: none;"
                " background-color: transparent;"
                " padding: 0px;"
                "}"
            )

    def _on_bs_source_rating_changed(self, value: int) -> None:
        """BeatSaver source 側 Rating 変更を共通同期処理へ渡す。"""
        self._set_bs_rating_value(value)

    def _on_bs_filter_rating_changed(self, value: int) -> None:
        """Loaded List Filter 側 Rating 変更を共通同期処理へ渡す。"""
        self._set_bs_rating_value(value)

    def _on_bs_source_votes_changed(self, value: int) -> None:
        """BeatSaver source 側 Votes 変更を共通同期処理へ渡す。"""
        self._set_bs_votes_value(value)

    def _on_bs_filter_votes_changed(self, value: int) -> None:
        """Loaded List Filter 側 Votes 変更を共通同期処理へ渡す。"""
        self._set_bs_votes_value(value)

    def _on_mapper_played_filter_changed(self, value: int) -> None:
        """Mapper Played スライダーと数値入力を同期して再フィルタする。"""
        normalized = max(0, min(int(value), self._mapper_played_filter_slider.maximum()))
        for widget in (self._mapper_played_filter_slider, self._mapper_played_filter_value):
            widget.blockSignals(True)
        self._mapper_played_filter_slider.setValue(normalized)
        self._mapper_played_filter_value.setValue(normalized)
        for widget in (self._mapper_played_filter_slider, self._mapper_played_filter_value):
            widget.blockSignals(False)
        self._apply_filter()

    def _show_preview_meta_context_menu(self, position) -> None:
        """プレビュー本文の右クリックメニューへ翻訳アクションを追加して表示する。"""
        menu = self._preview_meta_text.createStandardContextMenu()
        self._apply_preview_menu_theme(menu)
        selected_text = self._preview_meta_text.textCursor().selectedText().replace("\u2029", "\n")
        if selected_text.strip():
            menu.addSeparator()
            action = menu.addAction("Translate with Google")
            action.triggered.connect(lambda _checked=False, text=selected_text: self._translate_preview_text(text))
            action = menu.addAction(f"Translate with {self._mtran_settings.backend}")
            action.setEnabled(self._mtran_settings.enabled and self._mtran_reply is None and self._local_engine_job is None)
            mtran_text = selected_text.replace("\u2028", "\n")
            action.triggered.connect(
                lambda _checked=False, text=mtran_text: self._translate_preview_text_with_mtran(text)
            )
        menu.exec(self._preview_meta_text.mapToGlobal(position))

    def _translate_preview_text(self, text: str) -> None:
        """選択したプレビュー本文を Google Translate で開く。"""
        selected_text = text.strip()
        if not selected_text:
            return
        QDesktopServices.openUrl(
            QUrl(f"https://translate.google.com/?sl=auto&tl=ja&text={quote(selected_text)}&op=translate")
        )

    def _post_mtran(self, text: str) -> QNetworkReply:
        """設定の接続先へ翻訳を要求する。時間切れになったら中断する。"""
        settings = self._mtran_settings
        request = QNetworkRequest(QUrl(f"{settings.url}/translate"))
        request.setHeader(QNetworkRequest.KnownHeaders.ContentTypeHeader, "application/json")
        request.setAttribute(
            QNetworkRequest.Attribute.RedirectPolicyAttribute,
            QNetworkRequest.RedirectPolicy.ManualRedirectPolicy,
        )
        if settings.token:
            request.setRawHeader(b"Authorization", f"Bearer {settings.token}".encode("utf-8"))
        reply = self._mtran_network.post(request, settings.payload(text))
        timeout = QTimer(reply)
        timeout.setSingleShot(True)
        timeout.setTimerType(Qt.TimerType.PreciseTimer)
        timeout.timeout.connect(reply.abort)
        reply.finished.connect(timeout.stop)
        timeout.start(_MTRAN_TIMEOUT_MS)
        return reply

    def _update_translation_toggle(self) -> None:
        if self._mtran_settings.backend == "Ollama":
            self._mtran_toggle.setText("Ollama")
            set_tooltip(self._mtran_toggle, "Translate with local Ollama", "ローカル Ollama で翻訳します")
        elif self._mtran_settings.backend == mtran.TINYHONYAKUROUTER_BACKEND:
            self._mtran_toggle.setText("THR")
            set_tooltip(self._mtran_toggle, "Translate with TinyHonyakuRouter", "TinyHonyakuRouter で翻訳します")
        else:
            self._mtran_toggle.setText("MTran")
            set_tooltip(self._mtran_toggle, *mtran.toggle_tooltip(self._mtran_available))

    def _set_mtran_available(self, available: Optional[bool]) -> None:
        """MTranServer が使えるかを覚え、トグルの ToolTip を合わせる。分からない（None）ときは前の状態のまま。"""
        if available is None or available == self._mtran_available:
            return
        self._mtran_available = available
        self._update_translation_toggle()

    def _note_mtran_reply(self, reply: QNetworkReply) -> None:
        """翻訳の応答で使えるかを決める。送り済みの接続確認の結果より新しいので、そちらは捨てる。"""
        available = self._mtran_reply_availability(reply)
        if available is None:
            return
        probe = self._mtran_probe_reply
        self._mtran_probe_reply = None
        if probe is not None:
            probe.abort()
        self._set_mtran_available(available)

    def _reprobe_mtran_if_unavailable(self) -> None:
        """導入の案内を出しているときだけ確かめ直す（確認中は前の ToolTip のまま）。"""
        if self._mtran_available is False and self._mtran_probe_reply is None:
            self._probe_mtran()

    def _probe_mtran(self) -> None:
        """設定の接続先に MTranServer があるかを確かめる（非同期・短い時間切れ）。"""
        previous = self._mtran_probe_reply
        self._mtran_probe_reply = None
        if previous is not None:
            previous.abort()
        if self._mtran_settings.backend != "MTranServer":
            return
        request = QNetworkRequest(QUrl(f"{self._mtran_settings.url}/languages"))
        request.setAttribute(
            QNetworkRequest.Attribute.RedirectPolicyAttribute,
            QNetworkRequest.RedirectPolicy.ManualRedirectPolicy,
        )
        reply = self._mtran_network.get(request)
        timeout = QTimer(reply)
        timeout.setSingleShot(True)
        timeout.timeout.connect(reply.abort)
        reply.finished.connect(timeout.stop)
        timeout.start(mtran.PROBE_TIMEOUT_MS)
        self._mtran_probe_reply = reply
        reply.finished.connect(self._on_mtran_probe_finished)

    def _on_mtran_probe_finished(self) -> None:
        reply = self.sender()
        reply.deleteLater()
        if reply is not self._mtran_probe_reply:
            return  # 接続先を変えたあとに届いた前の確認
        self._mtran_probe_reply = None
        self._set_mtran_available(self._mtran_reply_availability(reply))

    @staticmethod
    def _mtran_reply_availability(reply: QNetworkReply) -> Optional[bool]:
        return mtran.availability(
            reply.attribute(QNetworkRequest.Attribute.HttpStatusCodeAttribute),
            timed_out=reply.error() in (
                QNetworkReply.NetworkError.OperationCanceledError,
                QNetworkReply.NetworkError.TimeoutError,
            ),
        )

    @staticmethod
    def _read_mtran_reply(reply: QNetworkReply) -> Tuple[str, str]:
        """応答から (訳文, エラー表示) を作る。"""
        error = reply.error()
        return mtran.read_result(
            reply.attribute(QNetworkRequest.Attribute.HttpStatusCodeAttribute),
            bytes(reply.readAll()) if reply.isOpen() else b"",
            timed_out=error in (
                QNetworkReply.NetworkError.OperationCanceledError,
                QNetworkReply.NetworkError.TimeoutError,
            ),
            failed=error != QNetworkReply.NetworkError.NoError,
        )

    def _translate_with_local_engine(self, text, *, preview):
        settings = self._mtran_settings
        tinyhonyakurouter = settings.backend == mtran.TINYHONYAKUROUTER_BACKEND
        title = "TinyHonyakuRouter" if tinyhonyakurouter else "Ollama"
        if self._local_engine_job is not None:
            if preview:
                # The active job calls _show_preview_description on completion.
                # Let it start the current selection without a retry click.
                self._mtran_preview_key = None
                self._set_mtran_status(ui_text(
                    "Waiting for the current translation…", "実行中の翻訳処理の完了を待機しています…"))
            return
        key = self._mtran_preview_key if preview else None

        def consent(details=None):
            box = QMessageBox(self)
            box.setWindowTitle(title)
            box.setTextFormat(Qt.TextFormat.PlainText)
            box.setText(details or ui_text(
                f"Download {ollama.MODEL}?\nSource: {ollama.SOURCE}\nEstimated size: about 3.3 GB",
                f"{ollama.MODEL} をダウンロードしますか？\n取得元: {ollama.SOURCE}\n見込み容量: 約 3.3 GB"))
            download = box.addButton(ui_text("Download", "ダウンロード"), QMessageBox.ButtonRole.AcceptRole)
            cancel = box.addButton(ui_text("Cancel", "キャンセル"), QMessageBox.ButtonRole.RejectRole)
            box.setDefaultButton(cancel)
            box.setEscapeButton(cancel)
            self._local_engine_consent = box
            box.exec()
            self._local_engine_consent = None
            accepted = box.clickedButton() is download
            box.deleteLater()
            return accepted

        def progress(message):
            if self._local_engine_job is job and (not preview or key == self._mtran_preview_key):
                self._set_mtran_status(message)

        def complete(translation, message):
            if self._local_engine_job is not job:
                return  # Settings changed or the request was cancelled.
            self._local_engine_job = None
            if preview and key != self._mtran_preview_key:
                self._show_preview_description()
                return
            if preview:
                self._mtran_preview_key = None
                if tinyhonyakurouter:
                    # Keep only the displayed result. The next request must resolve
                    # TinyHonyakuRouter's current default, including after a previous failure.
                    if translation:
                        self._preview_meta_text.setHtml(_preview_text_to_html(translation))
                    self._set_mtran_status(message, failed=not translation)
                    return
                if translation:
                    self._mtran_translations[key] = translation
                else:
                    self._mtran_preview_error = (key, message)
                self._show_preview_description()
            else:
                self._show_preview_description()
                if translation:
                    self._show_mtran_translation(title, translation)
                elif tinyhonyakurouter and (message == tinyhonyakurouter_client.NOT_RUNNING or message.startswith("TinyHonyakuRouter: No available engine")):
                    box = QMessageBox(QMessageBox.Icon.Information, title, message, parent=self)
                    needs_model = message != tinyhonyakurouter_client.NOT_RUNNING
                    labels = ("Prepare TinyHonyakuRouter model", "TinyHonyakuRouter のモデルを準備") if needs_model else tinyhonyakurouter_client.setup_label()
                    action = box.addButton(ui_text(*labels), QMessageBox.ButtonRole.AcceptRole)
                    box.addButton(QMessageBox.StandardButton.Cancel)
                    box.exec()
                    if box.clickedButton() is action:
                        tinyhonyakurouter_client.setup(self, self._btn_mtran_retry,
                            lambda: self._translate_preview_text_with_mtran(text), settings.target if needs_model else None)
                elif message != "Model download cancelled.":
                    QMessageBox.warning(self, title, message)

        self._local_engine_preview = preview
        # 「再試行」で始めた譜面説明の依頼だけ（選び直し・一覧の更新・右クリックの翻訳では付けない）。1 回使ったら戻す
        ask_download = preview and key is not None and key == self._mtran_ask_download_key
        if preview:
            self._mtran_ask_download_key = None
        if tinyhonyakurouter:
            job = tinyhonyakurouter_client.Translation(
                self._mtran_network, text, settings.target, progress, complete,
                settings.tinyhonyakurouter_source, ask_download=ask_download)
        else:
            job = ollama.Translation(
                self._mtran_network, settings.ollama_url,
                ollama.prompt(text, settings.ollama_source, settings.target),
                consent, progress, complete)
        self._local_engine_job = job
        job.start()

    def _translate_preview_text_with_mtran(self, text: str) -> None:
        """選択したプレビュー本文を MTranServer で翻訳し、別ウィンドウに表示する。"""
        if not self._mtran_settings.enabled or self._mtran_reply is not None or not text.strip():
            return
        if self._mtran_settings.backend != "MTranServer":
            self._translate_with_local_engine(text, preview=False)
            return
        reply = self._post_mtran(text)
        self._mtran_reply = reply
        reply.finished.connect(self._on_mtran_translation_finished)

    def _on_mtran_translation_finished(self) -> None:
        reply = self.sender()
        reply.deleteLater()
        if reply is not self._mtran_reply:
            return
        self._mtran_reply = None
        self._note_mtran_reply(reply)
        title = ui_text("MTranServer Translation", "MTranServer の翻訳")
        translation, message = self._read_mtran_reply(reply)
        if translation:
            self._show_mtran_translation(title, translation)
        else:
            QMessageBox.warning(self, title, message)

    def _abort_mtran_preview(self) -> None:
        """譜面説明の翻訳待ちをやめる。届いた応答は捨てる。"""
        self._mtran_preview_timer.stop()
        self._mtran_ask_download_key = None  # 「再試行」の印は、その依頼をやめたら捨てる（次の自動の依頼に付けない）
        if self._local_engine_job is not None and self._local_engine_preview and not self._local_engine_job.pulling:
            job, self._local_engine_job = self._local_engine_job, None
            job.cancel()
            if self._local_engine_consent is not None:
                self._local_engine_consent.reject()
        reply = self._mtran_preview_reply
        self._mtran_preview_reply = None
        self._mtran_preview_key = None
        if reply is not None:
            reply.abort()

    def _abort_mtran_requests(self) -> None:
        """譜面説明と選択した文の両方の翻訳待ちをやめる。"""
        self._abort_mtran_preview()
        if self._local_engine_job is not None:
            job, self._local_engine_job = self._local_engine_job, None
            job.cancel()
            if self._local_engine_consent is not None:
                self._local_engine_consent.reject()
        reply = self._mtran_reply
        self._mtran_reply = None
        if reply is not None:
            reply.abort()

    def _set_mtran_status(self, text: str, *, failed: bool = False) -> None:
        """譜面説明の下に翻訳の状態を表示する。失敗時は再実行と設定のボタンを出す。"""
        self._tinyhonyakurouter_offline = self._mtran_settings.backend == mtran.TINYHONYAKUROUTER_BACKEND and text == tinyhonyakurouter_client.NOT_RUNNING
        self._tinyhonyakurouter_missing_model = self._mtran_settings.backend == mtran.TINYHONYAKUROUTER_BACKEND and text.startswith("TinyHonyakuRouter: No available engine")
        # ボタンは譜面説明の欄の幅に収まる短い表記にする（THR は TinyHonyakuRouter の略。正式名は上の状態の文とツールチップに出す）
        labels, tips = ("Retry", "再試行"), ("Retry translation", "翻訳を再試行します")
        if self._tinyhonyakurouter_offline:
            tips = tinyhonyakurouter_client.setup_label()
            labels = ("Start THR", "THRを起動") if tips[0].startswith("Start") else ("Install THR", "自動翻訳(THR)を導入")
            tips = (tips[0], tips[1] + "します")
        if self._tinyhonyakurouter_missing_model:
            labels, tips = ("Prepare THR model", "THRのモデルを準備"), ("Prepare TinyHonyakuRouter model", "TinyHonyakuRouter のモデルを準備します")
        set_text(self._btn_mtran_retry, *labels)
        set_tooltip(self._btn_mtran_retry, *tips)
        self._mtran_status_label.setText(text)
        self._mtran_status_label.setVisible(bool(text))
        self._mtran_status_buttons.setVisible(failed)
        self._fit_mtran_status_layout(grow=True)
        # 文字の折り返しは表示の後で決まるので、もう一度合わせる
        QTimer.singleShot(0, self, lambda: self._fit_mtran_status_layout(grow=True))

    def _fit_mtran_status_layout(self, *, grow: bool = False) -> None:
        """翻訳の状態の文とボタンを、譜面説明の欄に収める。

        ボタンが横に並びきらない幅なら縦に並べる。grow のときは、状態の文とボタンの分だけ
        上の欄（譜面詳細）を縦に広げ、説明の欄と重ならないようにする（下の Batch の欄から取る）。
        """
        if not hasattr(self, "_btn_mtran_settings"):
            return  # 組み立ての途中
        col = self._preview_text_col
        row = self._mtran_status_buttons.layout()
        need = self._btn_mtran_retry.sizeHint().width() + row.spacing() + self._btn_mtran_settings.sizeHint().width()
        direction = QBoxLayout.Direction.LeftToRight if col.width() >= need else QBoxLayout.Direction.TopToBottom
        if row.direction() != direction:
            row.setDirection(direction)
        if not grow:
            return
        spacing = col.layout().spacing()
        want = self._preview_meta_text.minimumHeight()
        if not self._mtran_status_label.isHidden():
            want += spacing + self._mtran_status_label.heightForWidth(col.width())
        if not self._mtran_status_buttons.isHidden():
            want += spacing + self._mtran_status_buttons.sizeHint().height()
        short = want - col.height()
        if short <= 0:
            return
        sizes = self._right_splitter.sizes()
        if len(sizes) != 3:
            return
        take = min(short, max(0, sizes[1] - self._right_splitter.widget(1).minimumSizeHint().height()))
        if take > 0:
            self._right_splitter.setSizes([sizes[0] + take, sizes[1] - take, sizes[2]])

    def _show_preview_description(self) -> None:
        """譜面説明を表示する。翻訳が ON なら訳文に置き換え、無ければ翻訳を要求する。"""
        source = self._preview_description_text
        if not self._mtran_settings.enabled or not source:
            self._abort_mtran_preview()
            self._set_mtran_status("")
            self._preview_meta_text.setHtml(_preview_text_to_html(source))
            return
        key = (source, *self._mtran_settings.key)
        translation = None
        if self._mtran_settings.backend == mtran.TINYHONYAKUROUTER_BACKEND:
            key += (self._preview_selection_token,)
        else:
            translation = self._mtran_translations.get(key)
        self._preview_meta_text.setHtml(_preview_text_to_html(translation or source))
        if key == self._mtran_preview_key:
            return  # 同じ説明を翻訳している途中
        self._abort_mtran_preview()
        if self._mtran_preview_error[0] != key:
            self._mtran_preview_error = (None, "")
        if translation:
            self._set_mtran_status("")
        elif self._mtran_preview_error[0] == key:
            # 一覧の更新でも呼ばれるので、失敗した説明は自動では要求し直さない
            self._set_mtran_status(self._mtran_preview_error[1], failed=True)
        elif not self.isVisible():
            self._set_mtran_status("")
        else:
            self._mtran_preview_key = key
            self._set_mtran_status("Translating...")
            self._mtran_preview_timer.start()

    def _start_mtran_preview(self) -> None:
        """表示中の譜面説明の翻訳を要求する。"""
        if self._mtran_preview_key is None:
            return
        if self._mtran_settings.backend != "MTranServer":
            self._translate_with_local_engine(self._mtran_preview_key[0], preview=True)
            return
        reply = self._post_mtran(self._mtran_preview_key[0])
        self._mtran_preview_reply = reply
        reply.finished.connect(self._on_mtran_preview_finished)

    def _on_mtran_preview_finished(self) -> None:
        reply = self.sender()
        reply.deleteLater()
        if reply is not self._mtran_preview_reply:
            return
        key = self._mtran_preview_key
        self._mtran_preview_reply = None
        self._mtran_preview_key = None
        self._note_mtran_reply(reply)
        translation, message = self._read_mtran_reply(reply)
        if translation:
            self._mtran_translations[key] = translation
        else:
            self._mtran_preview_error = (key, message)
        self._show_preview_description()

    def _retry_translation_clicked(self):
        if self._tinyhonyakurouter_offline or self._tinyhonyakurouter_missing_model:
            tinyhonyakurouter_client.setup(self, self._btn_mtran_retry, self._retry_mtran_preview,
                                 self._mtran_settings.target if self._tinyhonyakurouter_missing_model else None)
        else:
            self._mtran_ask_download_key = None
            self._retry_mtran_preview()
            # この再試行で始まる依頼（キー）だけに印を付ける。譜面を選び直すとキーが変わるので付かない。
            # 翻訳中で新しい依頼を始めなかったときは付けない
            if self._mtran_preview_timer.isActive():
                self._mtran_ask_download_key = self._mtran_preview_key

    def _retry_mtran_preview(self) -> None:
        self._mtran_preview_error = (None, "")
        self._show_preview_description()

    def _on_mtran_toggled(self, checked: bool) -> None:
        mtran.save_mtran_enabled(checked)
        self._mtran_settings = replace(self._mtran_settings, enabled=checked)
        if not checked:
            self._abort_mtran_requests()
        else:
            self._reprobe_mtran_if_unavailable()
        self._retry_mtran_preview()

    def reload_mtran_settings(self) -> None:
        """Settings で変えた翻訳の設定を、表示中の譜面説明に反映する。"""
        enabled = self._mtran_toggle.isChecked()
        previous = self._mtran_settings.key
        previous_backend = self._mtran_settings.backend
        self._mtran_settings = replace(mtran.load_mtran_settings(), enabled=enabled)
        self._update_translation_toggle()
        if self._mtran_settings.key != previous:
            self._abort_mtran_requests()
            self._retry_mtran_preview()
        if self._mtran_settings.url != previous[1] or self._mtran_settings.backend != previous_backend:
            # 接続先を変えたら確かめ直す。結果が出るまでは前の ToolTip のまま
            self._probe_mtran()

    def _show_mtran_translation(self, title: str, translation: str) -> None:
        if self._mtran_dialog is not None:
            self._mtran_dialog.close()
            self._mtran_dialog.deleteLater()
        dialog = QDialog(self)
        self._mtran_dialog = dialog
        dialog.setWindowTitle(title)
        dialog.resize(540, 280)
        layout = QVBoxLayout(dialog)
        result = QTextEdit(dialog)
        result.setReadOnly(True)
        result.setPlainText(translation)
        layout.addWidget(result)
        buttons = QDialogButtonBox(QDialogButtonBox.StandardButton.Close, dialog)
        localize_button_box(buttons)
        buttons.rejected.connect(dialog.reject)
        layout.addWidget(buttons)
        dialog.show()

    def _build_list_state_payload(self, entries: List[MapEntry], source_key: str, sort_mode: str, last_load_text: str) -> Optional[dict]:
        # 再起動後に「最後に見ていた画面」を戻すための最小 state。
        # entries が空でも filter 状態は保存したいので payload 自体は常に返す。
        return {
            "source": source_key,
            "sort_mode": sort_mode,
            "last_load_text": last_load_text,
            "open_path": self._open_edit.text().strip(),
            "open_service": str(self._svc_combo.currentData() or "none"),
            "bs_query": self._bs_query_edit.text().strip(),
            "bs_date_mode": self._current_bs_date_mode(),
            "bs_max_maps": self._bs_max_maps.value(),
            "bs_days": self._bs_days.value(),
            "bs_from_date": self._bs_from_date.date().toString("yyyy-MM-dd"),
            "bs_to_date": self._bs_to_date.date().toString("yyyy-MM-dd"),
            "bs_min_rating": self._bs_min_rating.value(),
            "bs_min_votes": self._bs_min_votes.value(),
            "mapper_played_min": self._mapper_played_filter_slider.value(),
            "bs_unranked_only": self._cb_bs_unranked.isChecked(),
            "bs_exclude_ai": self._cb_bs_no_ai.isChecked(),
            "entries": [entry.to_dict() for entry in entries],
        }

    def _restore_saved_snapshot_state(self) -> None:
        """保存済み Snapshot 一覧状態を読み戻して必要なら表示へ反映する。"""
        state = self._restored_snapshot_state
        self._restored_snapshot_state = None
        if not state:
            return

        source = str(state.get("source") or "").strip().lower()
        sort_mode = str(state.get("sort_mode") or "status_desc").strip() or "status_desc"
        last_load_text = str(state.get("last_load_text") or "").strip()
        source_button = {
            "ss": self._rb_ss,
            "bl": self._rb_bl,
            "acc": self._rb_acc_rl,
            "acc_rl": self._rb_acc_rl,
            "open": self._rb_open,
        }.get(source)
        if source:
            self._snapshot_source_key = source
        self._snapshot_sort_mode = sort_mode
        if last_load_text:
            self._snapshot_last_load_text = last_load_text
        if source_button is not None:
            self._last_snapshot_source_button = source_button
            if not self._is_maps_tab():
                source_button.setChecked(True)

        self._open_edit.setText(str(state.get("open_path") or ""))
        open_service = str(state.get("open_service") or "none")
        open_index = self._svc_combo.findData(open_service)
        if open_index >= 0:
            self._svc_combo.setCurrentIndex(open_index)

        raw_entries = state.get("entries")
        if not isinstance(raw_entries, list):
            return
        restored_entries: List[MapEntry] = []
        for item in raw_entries:
            if not isinstance(item, dict):
                continue
            try:
                restored_entries.append(MapEntry.from_dict(item))
            except Exception:
                continue
        if not restored_entries:
            return
        # 方式の記録が無い保存状態は、PPv3 に対応する前のもの（PPv2）
        self._snapshot_pp_mode = ss_realm.normalize_mode(state.get("pp_mode") or ss_realm.PPV2)
        self._update_score_headers()

        # 保存済みエントリは既に全サービス列の値を持っている（to_dict）。
        # ここで巨大なスコアキャッシュ（数十MB）を同期パースして再計算すると
        # 「Loading saved view...」が長時間ブロックするため、まず保存値のまま即描画し、
        # サービス列の最新化はバックグラウンドで行って完了後に静かに差し替える。
        self._snapshot_all_entries = _enrich_entries_with_beatsaver_cache(restored_entries)
        self._snapshot_filtered = list(self._snapshot_all_entries)
        self._snapshot_loaded_source_key = self._snapshot_source_key
        self._snapshot_loaded_signature = None
        self._snapshot_loaded_steam_id = self._steam_id
        # 列が埋まる前に閉じた一覧は、値がまだ無いので空欄で表示する
        self._snapshot_columns_pending = bool(state.get("columns_pending"))
        if not self._is_maps_tab():
            self._activate_table_for_tab(self._source_tab_snapshot_idx)
            self._apply_saved_sort_for_current_tab()
            self._apply_filter()
        self._start_snapshot_service_refresh()
        self._queue_beatsaver_cache_for_shown_columns("snapshot", self._snapshot_all_entries)

    def _on_pp_mode_changed(self) -> None:
        """PPv2 / PPv3 の選択が変わったとき、読み込み済みの一覧の ScoreSaber の値を差し替える。"""
        mode = ss_realm.load_mode()
        if mode == self._snapshot_pp_mode and self._snapshot_refresh_mode in (None, mode):
            return
        if self._snapshot_all_entries or self._snapshot_loaded_source_key == "ss":
            self._start_snapshot_service_refresh()
        else:
            self._snapshot_pp_mode = mode
            self._update_score_headers()
            self._update_count_label()

    def _start_snapshot_service_refresh(self, *, loaded: bool = False, accsaber_updated: bool = False) -> None:
        """Snapshot のサービス列を、選択中の方式で UI をブロックせずに埋める・最新化する。

        loaded: 読み込んだ直後の一覧。行そのものは最新なので、列だけを埋める。
        accsaber_updated: AccSaber の全マップが更新された。AccSaber の一覧は行から読み込み直す。
        """
        entries = self._snapshot_all_entries
        source_key = self._snapshot_loaded_source_key
        if not entries and source_key != "ss":
            return
        mode = ss_realm.load_mode()
        mode_changed = mode != self._snapshot_pp_mode
        self._snapshot_refresh_mode = mode
        self._snapshot_restore_generation += 1
        generation = self._snapshot_restore_generation
        # 列がまだ空の一覧は、途中でプレイヤーが変わっても、読み込んだプレイヤーの値で埋める
        steam_id = self._snapshot_loaded_steam_id if self._snapshot_columns_pending else self._steam_id
        # スレッド側でのミューテーションが表示中のオブジェクトに干渉しないよう複製で処理する。
        entries_copy = _clone_entries(entries)
        self._replay_urls_before_refresh = _filled_replay_urls(entries)

        open_ss = source_key == "open" and self._svc_combo.currentData() == "scoresaber"
        # 保存した表示から復元した一覧（署名が None）は、行を保ったまま列だけを最新化する
        reload_rows = accsaber_updated and self._snapshot_loaded_signature is not None
        loaded_open = self._snapshot_loaded_open if source_key == "open" else None
        self._update_columns_status()

        def _task() -> None:
            refreshed = entries_copy
            try:
                if source_key == "ss" and (mode_changed or (mode == ss_realm.PPV3 and not loaded)):
                    refreshed = load_ss_maps(steam_id, mode=mode)
                elif reload_rows and source_key == "acc_rl":
                    refreshed = load_accsaber_reloaded_maps(steam_id, "all", check_new_batches=False)
                elif reload_rows and loaded_open is not None and loaded_open[1] == "accsaber_rl":
                    refreshed = load_bplist_maps(*loaded_open, steam_id)
                elif mode_changed and (open_ss or any(entry.source == "scoresaber" for entry in entries_copy)):
                    refreshed = _snapshot_logic().rebuild_ss_entries(entries_copy, steam_id, mode)
                _refresh_snapshot_entries_service_columns(refreshed, steam_id, mode)
            except Exception as exc:  # noqa: BLE001
                import traceback
                traceback.print_exc()
                self._snapshot_refresh_signals.failed.emit(generation, str(exc))
                return
            self._snapshot_refresh_signals.done.emit(generation, refreshed)
            # 表示を待たせないよう、列を埋めた後に確認する（保存済みの情報が古いときだけ通信する）
            from .accsaber_reloaded import update_all_maps_cache_if_stale
            if update_all_maps_cache_if_stale():
                self._snapshot_refresh_signals.accsaber_updated.emit()

        def _start() -> None:
            if generation != self._snapshot_restore_generation:
                return  # 別の一覧の読み込みが始まっている
            worker = threading.Thread(target=_task, daemon=True)
            gc_pause.pause_while(worker.is_alive)
            worker.start()

        # 大きなファイルの解析中は画面も止まるため、一覧の先頭を表示してから始める
        QTimer.singleShot(_COLUMNS_START_DELAY_MS, self, _start)

    def _update_columns_status(self) -> None:
        """サービス列を読み込んでいる間は、その旨を表示し、値の揃っていない一覧を出力できないようにする。"""
        busy = self._snapshot_refresh_mode is not None and bool(self._snapshot_all_entries) and not self._is_maps_tab()
        self._columns_status_label.setVisible(busy)
        self._btn_export.setEnabled(not busy and (not self._snapshot_columns_failed or self._is_maps_tab()))

    def _on_accsaber_maps_updated(self) -> None:
        """保存済みの AccSaber の全マップが更新されたとき、表示中の一覧に反映する。"""
        if not self._btn_load.isEnabled() or self._snapshot_refresh_mode is not None:
            # 別の読み込みの途中。更新前のファイルを読んでいることがあるため、終わってから反映する
            QTimer.singleShot(500, self, self._on_accsaber_maps_updated)
            return
        self._start_snapshot_service_refresh(accsaber_updated=True)

    def _on_snapshot_service_refresh_failed(self, generation: int, message: str) -> None:
        """サービス列を埋められなかったとき、一覧は残し、読み込み直後ならエラーを表示する。"""
        if generation != self._snapshot_restore_generation:
            return
        self._snapshot_refresh_mode = None
        self._chart_timer.start(200)
        was_pending, self._snapshot_columns_pending = self._snapshot_columns_pending, False
        if was_pending:
            # 値の揃っていない一覧を、出力・保存したり、次に開いたときに使い回したりしない
            self._snapshot_columns_failed = True
            self._snapshot_loaded_signature = None
            self._save_state_after_fill = False
        self._update_columns_status()
        if was_pending:
            self._refill_table(self._snapshot_table)
            QMessageBox.critical(self, _LOAD_ERROR_TITLE(), message)

    def _on_snapshot_service_refresh_done(self, generation: int, entries: List[MapEntry]) -> None:
        """バックグラウンドで埋めた Snapshot のサービス列を表示へ反映する。"""
        # 復元・読み込みの後にユーザーが別ソースを Load 済みなら世代が進んでおり、反映しない。
        if generation != self._snapshot_restore_generation:
            return
        mode = self._snapshot_refresh_mode or self._snapshot_pp_mode
        self._snapshot_refresh_mode = None
        self._chart_timer.start(200)
        was_pending, self._snapshot_columns_pending = self._snapshot_columns_pending, False
        self._snapshot_columns_failed = False
        self._update_columns_status()
        # 読み込んだ直後の列は、一覧と同じプレイヤーの値なので、途中でプレイヤーが変わっても埋める
        if self._snapshot_loaded_steam_id != self._steam_id and not was_pending:
            return
        try:
            mode_changed = mode != self._snapshot_pp_mode
            self._snapshot_pp_mode = mode
            self._update_score_headers()
            if _same_charts(self._snapshot_all_entries, entries):
                self._apply_refreshed_values(entries, refill_all=was_pending or mode_changed)
            else:
                self._replace_snapshot_entries(entries)
        except Exception:  # noqa: BLE001
            import traceback
            traceback.print_exc()
        if self._snapshot_table not in self._render_jobs:
            self._save_state_if_needed()

    def _replace_snapshot_entries(self, entries: List[MapEntry]) -> None:
        """Snapshot の一覧を、行の構成が違う新しい一覧に差し替える。"""
        self._snapshot_all_entries = entries
        self._snapshot_filtered = list(entries)
        if self._is_maps_tab():
            # 裏の表に前の一覧の行を残さない。タブを切り替えたときに描く
            self._render_jobs.pop(self._snapshot_table, None)
            self._snapshot_table.setRowCount(0)
            self._snapshot_refilter_needed = True
            return
        # アクティブなバッファも新しいリストへ差し替えてから再フィルタ／再描画する。
        self._all_entries = self._snapshot_all_entries
        self._apply_filter()
        self._sync_active_table_state()

    def _apply_refreshed_values(self, entries: List[MapEntry], refill_all: bool) -> None:
        """同じ並びの entries の値を表示中の行へ写し、変わったセルだけを描き直す（選択とスクロール位置を保つ）。"""
        self._reload_reweights()
        changed_ids: set[int] = set()
        full_ids: set[int] = set()
        stars_changed = False
        for current, new in zip(self._snapshot_all_entries, entries):
            changed = _copy_changed_fields(current, new, self._replay_urls_before_refresh.get(id(current)))
            if changed:
                changed_ids.add(id(current))
                stars_changed = stars_changed or "stars" in changed
                if not changed <= _SERVICE_FIELDS:
                    full_ids.add(id(current))
        if self._is_maps_tab():
            # 絞り込みの条件は Maps タブのものになっているため、Snapshot タブに戻ったときに絞り込み直す
            self._snapshot_refilter_needed = self._snapshot_refilter_needed or stars_changed or bool(changed_ids and not refill_all) or bool(full_ids)
        elif changed_ids:
            # ★などが変わって、絞り込みの結果が変わることがある
            result, _ = self._filter_entries()
            if len(result) != len(self._filtered) or any(a is not b for a, b in zip(result, self._filtered)):
                self._apply_filter()
                return
        self._update_count_label()
        self._refill_table(self._snapshot_table, None if refill_all else changed_ids, full_ids)

    def _save_state_if_needed(self) -> None:
        """読み込んだ一覧を、列を埋めて描き終えてから 1 回だけ保存する。"""
        if self._save_state_after_fill and self._snapshot_refresh_mode is None:
            self._save_state_after_fill = False
            self._save_window_state()

    def _restore_saved_maps_state(self) -> None:
        """保存済み Maps 一覧状態を読み戻して必要なら表示へ反映する。"""
        state = self._restored_maps_state
        self._restored_maps_state = None
        if not state:
            return

        source = str(state.get("source") or "").strip().lower()
        sort_mode = str(state.get("sort_mode") or "date_desc").strip() or "date_desc"
        last_load_text = str(state.get("last_load_text") or "").strip()
        source_buttons = {
            "ss": self._rb_ss,
            "bl": self._rb_bl,
            "acc": self._rb_acc_rl,
            "acc_rl": self._rb_acc_rl,
            "bs": self._rb_bs,
            "open": self._rb_open,
        }
        source_button = source_buttons.get(source)
        if source:
            self._maps_source_key = source
        self._maps_sort_mode = sort_mode
        if last_load_text:
            self._maps_last_load_text = last_load_text
        if source_button is not None and self._is_maps_tab():
            source_button.setChecked(True)

        self._open_edit.setText(str(state.get("open_path") or ""))
        open_service = str(state.get("open_service") or "none")
        open_index = self._svc_combo.findData(open_service)
        if open_index >= 0:
            self._svc_combo.setCurrentIndex(open_index)

        self._bs_query_edit.setText(str(state.get("bs_query") or ""))
        self._bs_max_maps.setValue(int(state.get("bs_max_maps") or 1000))
        self._bs_days.setValue(int(state.get("bs_days") or 7))
        bs_date_mode = str(state.get("bs_date_mode") or "days")
        from_date = QDate.fromString(str(state.get("bs_from_date") or ""), "yyyy-MM-dd")
        to_date = QDate.fromString(str(state.get("bs_to_date") or ""), "yyyy-MM-dd")
        if bs_date_mode == "days":
            # "Last N days" モードでは常に今日基準でピッカーを更新する
            self._sync_bs_dates_from_days()
        else:
            if to_date.isValid():
                self._bs_to_date.setDate(to_date)
            if from_date.isValid():
                self._bs_from_date.setDate(from_date)
        self._bs_all_label.setChecked(bs_date_mode == "none")
        self._bs_window_label.setChecked(bs_date_mode == "days")
        self._bs_from_label.setChecked(bs_date_mode == "dates")
        if bs_date_mode not in ("none", "dates", "days"):
            self._bs_window_label.setChecked(True)
        self._apply_bs_date_mode_ui()
        self._set_bs_rating_value(int(state.get("bs_min_rating") or 50))
        self._set_bs_votes_value(int(state.get("bs_min_votes") or 0))
        self._on_mapper_played_filter_changed(int(state.get("mapper_played_min") or 0))
        self._cb_bs_unranked.setChecked(bool(state.get("bs_unranked_only", True)))
        self._cb_bs_no_ai.setChecked(bool(state.get("bs_exclude_ai", True)))

        raw_entries = state.get("entries")
        if not isinstance(raw_entries, list):
            return
        restored_entries: List[MapEntry] = []
        for item in raw_entries:
            if not isinstance(item, dict):
                continue
            try:
                restored_entries.append(MapEntry.from_dict(item))
            except Exception:
                continue
        if not restored_entries:
            return

        for entry in restored_entries:
            _apply_beatsaver_meta(entry, None)

        self._maps_all_entries = _enrich_entries_with_beatsaver_cache(restored_entries)
        # 保存状態には前回表示時点の played 情報しか入っていないため、
        # Maps 読み込み完了時（_on_load_finished_impl）と同じく
        # キャッシュ済みの SS / BL スコアをここでも再適用する。
        # 表の再構築はこの直後の _apply_filter() が行うので行単位の更新は不要。
        # スコアキャッシュは数十 MB あるので、読み込みは別スレッドで行い、その間も画面を動かす
        _entries, _sid = self._maps_all_entries, self._steam_id
        self._run_blocking_io(lambda: _refresh_entries_from_cached_player_scores(_entries, _sid))
        self._maps_filtered = list(self._maps_all_entries)
        self._maps_loaded_source_key = self._maps_source_key
        self._maps_loaded_steam_id = self._steam_id
        if self._is_maps_tab():
            self._activate_table_for_tab(self._source_tab_maps_idx)
            self._apply_saved_sort_for_current_tab()
            self._apply_filter()
        self._queue_beatsaver_cache_for_shown_columns("maps", self._maps_all_entries)

    def changeEvent(self, event) -> None:  # type: ignore[override]
        """ウィンドウが非アクティブになったら開いている編集エディタを閉じる。

        別アプリへ切り替えて貼り付ける等でフォーカスが外れても、テキスト選択用の
        読み取り専用エディタが残らないようにする（Qt 既定では非アクティブ化では
        エディタが閉じないため）。
        """
        super().changeEvent(event)
        if event.type() == QEvent.Type.ActivationChange and not self.isActiveWindow():
            for tbl in (self._snapshot_table, self._maps_table):
                deleg = tbl.itemDelegate()
                if isinstance(deleg, _NoFocusItemDelegate):
                    deleg.close_open_editors()
        if event.type() == QEvent.Type.ActivationChange and self.isActiveWindow():
            # 前面に戻ったとき、ゲームや設定画面での変更を反映する
            self._refresh_memo_index()

    def closeEvent(self, event) -> None:  # type: ignore[override]
        """終了時に現在のウィンドウ状態を保存してから閉じる。"""
        self._chart_timer.stop()
        self._clear_chart_queue()
        self._abort_mtran_requests()
        if self._mtran_dialog is not None:
            self._mtran_dialog.close()
        app = QApplication.instance()
        if app is not None:
            app.removeEventFilter(self)
        self._save_window_state()
        super().closeEvent(event)

    def _apply_secondary_button_theme(self) -> None:
        """登録済みの補助ボタン群へ共通テーマを再適用する。"""
        style = _secondary_button_stylesheet()
        for button in self._secondary_buttons:
            button.setStyleSheet(style)

    def _apply_export_button_theme(self) -> None:
        """Export ボタンへ OS / テーマに応じた見た目を適用する。"""
        if _is_windows_light_app_light():
            self._btn_export.setMinimumHeight(30)
            self._btn_export.setMinimumWidth(104)
            self._btn_export.setStyleSheet(
                "QPushButton { font-weight: bold; padding: 3px 14px; }"
            )
        else:
            self._btn_export.setMinimumHeight(26)
            self._btn_export.setMinimumWidth(0)
            self._btn_export.setStyleSheet(
                "QPushButton { font-weight: bold; padding: 2px 8px; }"
            )

    def apply_theme(self) -> None:
        """テーマ切替後に呼び出してテーブルスタイルと行色を更新する。"""
        self._apply_secondary_button_theme()
        self._apply_export_button_theme()
        self._source_tabs.setStyleSheet(self._source_tabs_stylesheet())
        self._snapshot_table.setStyleSheet(self._playlist_table_stylesheet())
        self._maps_table.setStyleSheet(self._playlist_table_stylesheet())
        self._apply_preview_meta_frame_theme()
        # アクティブなテーブルを更新
        if self._all_entries:
            self._refresh_table(self._filtered)
        # 非アクティブなテーブルも行色を更新する
        if self._table is self._snapshot_table and self._maps_filtered:
            saved_table = self._table
            self._table = self._maps_table
            self._refresh_table(self._maps_filtered)
            self._table = saved_table
        elif self._table is self._maps_table and self._snapshot_filtered:
            saved_table = self._table
            self._table = self._snapshot_table
            self._refresh_table(self._snapshot_filtered)
            self._table = saved_table

    def can_reuse_filter_preset_source(self, source: str) -> bool:
        """Stats 画面からの遷移時に既存 Snapshot データを再利用できるか判定する。"""
        source_key = str(source or "").strip().lower()
        return (
            source_key == self._snapshot_loaded_source_key
            and (source_key != "ss" or self._snapshot_pp_mode == ss_realm.load_mode())
            and bool(self._snapshot_all_entries)
            and self._snapshot_loaded_steam_id == self._steam_id
            # スナップショットの取得などでデータが更新されていたら読み込み直す
            and self._snapshot_loaded_signature is not None
            and self._snapshot_loaded_signature == _snapshot_data_signature(self._steam_id)
        )

    def apply_filter_preset(
        self,
        source: str,
        star_min: float = 0.0,
        star_max: float = 20.0,
        categories: Optional[List[str]] = None,
        show_cleared: bool = True,
        show_nf: bool = True,
        show_unplayed: bool = True,
        show_queued: bool = False,
        sort_mode: str = "status_desc",
    ) -> None:
        """Stats 画面からの遷移用。ソース・星範囲・カテゴリ・ソートをプリセットして Load する。

        source: "ss" | "bl" | "acc" | "acc_rl"
        categories: None = 全カテゴリ / ["true"/"standard"/"tech"] で絞り込み
        sort_mode: "status_desc" | "pp_high" | "ap_high" など
        """
        source_key = str(source or "").strip().lower()

        # 検索中のまま Snapshot 側へ切り替えると、検索の結果が Snapshot の一覧に入り、タブも無効のまま残るため中止する
        if self._inline_progress_active:
            self._cancel_inline_load()

        # ソースラジオボタンを切り替え（シグナルで _on_source_changed が呼ばれる）
        _rb_map = {"ss": self._rb_ss, "bl": self._rb_bl, "acc": self._rb_acc_rl, "acc_rl": self._rb_acc_rl}
        rb = _rb_map.get(source_key)
        if rb is not None:
            rb.setChecked(True)

        # source 切替後の既定値で前回フィルタをクリアする
        self._reset_filters()

        # 星範囲を設定（シグナルを一時ブロックして二重フィルタを防ぐ）
        self._star_min.blockSignals(True)
        self._star_max.blockSignals(True)
        self._star_min.setValue(star_min)
        self._star_max.setValue(star_max)
        self._star_min.blockSignals(False)
        self._star_max.blockSignals(False)

        # カテゴリチェックボックスを設定
        for cat, cb in [
            ("true", self._cb_cat_true),
            ("standard", self._cb_cat_standard),
            ("tech", self._cb_cat_tech),
        ]:
            cb.blockSignals(True)
            cb.setChecked(categories is None or cat in categories)
            cb.blockSignals(False)

        # Status チェックを設定
        for checked, cb in [
            (show_cleared, self._cb_sts_cleared),
            (show_nf, self._cb_sts_nf),
            (show_unplayed, self._cb_sts_unplayed),
            (show_queued, self._cb_sts_queued),
        ]:
            cb.blockSignals(True)
            cb.setChecked(checked)
            cb.blockSignals(False)

        # Export スタイルを Split by ★ / Category に設定
        self._rb_exp_split.setChecked(True)

        # ソートインジケータを sort_mode に合わせて設定
        sort_col, sort_order = _sort_indicator_from_mode(sort_mode, self._column_service("snapshot"))
        self._table.horizontalHeader().setSortIndicator(sort_col, sort_order)
        self._update_sort_label()

        can_reuse_loaded_snapshot = self.can_reuse_filter_preset_source(source_key)
        if can_reuse_loaded_snapshot:
            self._source_tabs.blockSignals(True)
            self._source_tabs.setCurrentIndex(self._source_tab_snapshot_idx)
            self._source_tabs.blockSignals(False)
            self._activate_table_for_tab(self._source_tab_snapshot_idx)
            self._all_entries = self._snapshot_all_entries
            self._filtered = self._snapshot_filtered
            self._apply_filter()
            return

        # データをロード
        self._mark_load_time()
        self._load_data(reset_filters=False)

    # ──────────────────────────────────────────────────────────────────────────
    # ソース選択イベント
    # ──────────────────────────────────────────────────────────────────────────

    def _on_source_changed(self, btn, checked: bool) -> None:
        """ソース切替時に対象タブ・UI 表示・ヘッダ状態をまとめて更新する。"""
        if checked:
            current_source_key = self._current_source_key()
            if current_source_key == "bs":
                self._maps_source_key = current_source_key
            else:
                self._snapshot_source_key = current_source_key
            if btn is not self._rb_bs and isinstance(btn, QRadioButton):
                self._last_snapshot_source_button = btn
            target_tab = self._source_tab_maps_idx if self._rb_bs.isChecked() else self._source_tab_snapshot_idx
            if self._source_tabs.currentIndex() != target_tab:
                self._source_tabs.blockSignals(True)
                self._source_tabs.setCurrentIndex(target_tab)
                self._source_tabs.blockSignals(False)
                self._apply_highest_diff_only_for_current_tab()
                self._activate_table_for_tab(target_tab)
                self._apply_saved_sort_for_current_tab()
                self._update_table_visual_mode()
        open_mode = self._rb_open.isChecked()
        beatsaver_mode = self._rb_bs.isChecked()
        self._open_edit.setEnabled(open_mode)
        self._btn_browse.setEnabled(open_mode)
        self._svc_label.setEnabled(open_mode)
        self._svc_combo.setEnabled(open_mode)
        self._btn_add_to_batch.setVisible(not open_mode)
        # open 以外のソースに切り替えたらヘッダを元に戻す
        if not open_mode:
            hdr_item = self._table.horizontalHeaderItem(_COL_ACC_CAT)
            if hdr_item is not None:
                hdr_item.setText("Category")
        # Filter / Export UI をソース状態に合わせて更新
        self._update_filter_export_ui()
        # ソースに応じて PP / Acc / Rank 列ヘッダを切り替え
        self._update_score_headers()

    def _on_source_tab_changed(self, index: int) -> None:
        """Snapshot / Maps タブ切替時に Load フッタと表示状態を切り替える。"""
        # Batch Export / Quick Presets のリストにフォーカスが残っていると
        # タブへ戻っても ↑↓ の行移動が効かなくなるため、切替時に解放する。
        _release_navigation_blocking_focus()
        if index == self._source_tab_maps_idx:
            if not self._rb_bs.isChecked():
                self._rb_bs.setChecked(True)
            if self._restored_maps_state:
                self._schedule_deferred_maps_restore()
            self._set_load_footer_host(self._maps_load_host)
        elif self._rb_bs.isChecked():
            self._last_snapshot_source_button.setChecked(True)
            self._set_load_footer_host(self._snapshot_load_host)
        else:
            self._set_load_footer_host(self._snapshot_load_host)
        self._apply_highest_diff_only_for_current_tab()
        self._activate_table_for_tab(index)
        self._apply_saved_sort_for_current_tab()
        self._update_table_visual_mode()
        self._update_score_headers()
        if index == self._source_tab_maps_idx:
            set_text(self._btn_load, "🔍  Search", "🔍  検索")
        else:
            set_text(self._btn_load, "⏵  Load", "⏵  読み込み")

    def _set_load_footer_host(self, host: QWidget) -> None:
        """Load ボタン行を Snapshot 側または Maps 側のホストへ付け替える。"""
        current_parent = self._load_footer_widget.parentWidget()
        if current_parent is host:
            return
        if current_parent is self._snapshot_load_host:
            self._snapshot_load_host_layout.removeWidget(self._load_footer_widget)
        elif current_parent is self._maps_load_host:
            self._maps_load_host_layout.removeWidget(self._load_footer_widget)
        if host is self._snapshot_load_host:
            self._snapshot_load_host_layout.addWidget(self._load_footer_widget)
        elif host is self._maps_load_host:
            self._maps_load_host_layout.addWidget(self._load_footer_widget)
        self._snapshot_load_host.setVisible(host is self._snapshot_load_host)
        self._maps_load_host.setVisible(host is self._maps_load_host)

    def select_source_tab(self, tab_name: str) -> None:
        """外部呼び出し用に Snapshot / Maps タブを名前で選択する。"""
        target = (tab_name or "snapshot").strip().lower()
        if target == "maps":
            self._source_tabs.setCurrentIndex(self._source_tab_maps_idx)
            return
        self._source_tabs.setCurrentIndex(self._source_tab_snapshot_idx)

    def _update_filter_export_ui(self) -> None:
        """現在のソース/サービス設定に応じて Filter・Export の表示状態を更新する。"""
        is_acc = self._rb_acc_rl.isChecked() or (
            self._rb_open.isChecked() and self._svc_combo.currentData() == "accsaber_rl"
        )
        is_rl = self._rb_acc_rl.isChecked() or (
            self._rb_open.isChecked() and self._svc_combo.currentData() == "accsaber_rl"
        )
        is_bs = self._rb_bs.isChecked()
        is_maps = self._is_maps_tab()
        if is_acc:
            set_text(self._rb_exp_split, "Split by Category (True / Standard / Tech)", "カテゴリごとに分割 (True / Standard / Tech)")
            set_tooltip(self._rb_exp_split, "Export a separate file for each category", "カテゴリごとにファイルを分割して出力します")
            self._rb_exp_split_alt.setVisible(False)
            if self._rb_exp_split_alt.isChecked():
                self._rb_exp_split.setChecked(True)
        elif is_maps:
            set_text(self._rb_exp_split, "Split by Week", "週ごとに分割")
            set_tooltip(
                self._rb_exp_split,
                "Export a separate file for each Monday–Sunday week",
                "月曜から日曜までの1週間ごとにファイルを分割して出力します",
            )
            set_text(self._rb_exp_split_alt, "Split by Month", "月ごとに分割")
            set_tooltip(
                self._rb_exp_split_alt,
                "Export a separate file for each calendar month",
                "1日から月末までの1か月ごとにファイルを分割して出力します",
            )
            self._rb_exp_split_alt.setVisible(True)
        else:
            set_text(self._rb_exp_split, "Split by ★", "★ごとに分割")
            set_tooltip(self._rb_exp_split, "Export a separate file for each star rating", "★ごとにファイルを分割して出力します")
            self._rb_exp_split_alt.setVisible(False)
            if self._rb_exp_split_alt.isChecked():
                self._rb_exp_split.setChecked(True)
        # Category filter チェックボックスは AccSaber / AccSaber RL のときのみ表示
        for w in [self._cat_filter_label, self._cb_cat_true, self._cb_cat_standard, self._cb_cat_tech]:
            w.setVisible(is_acc)
        # ★レンジは AccSaber / AccSaber RL / BeatSaver では非表示
        for w in [self._star_label, self._star_min, self._star_sep_label, self._star_max]:
            w.setVisible(not is_acc and not is_bs)
        self._cb_sts_queued.setVisible(is_rl)
        self._cb_bs_not_downloaded.setVisible(is_bs)
        self._cb_bs_downloaded.setVisible(is_bs)
        self._bs_filter_row_widget.setVisible(is_bs)
        self._bs_post_filter_widget.setVisible(is_maps)
        self._bs_post_filter_label.setVisible(is_bs)
        self._bs_filter_rating_label.setVisible(is_bs)
        self._bs_filter_min_rating.setVisible(is_bs)
        self._bs_filter_rating_value_label.setVisible(is_bs)
        self._bs_filter_votes_label.setVisible(is_bs)
        self._bs_filter_min_votes.setVisible(is_bs)
        self._bs_filter_votes_value_label.setVisible(is_bs)
        self._mapper_played_filter_label.setVisible(is_maps)
        self._mapper_played_filter_slider.setVisible(is_maps)
        self._mapper_played_filter_value.setVisible(is_maps)
        self._btn_download_selected.setVisible(is_bs)
        if hasattr(self, "_btn_mapper_top"):
            self._btn_mapper_top.setVisible(is_maps)
        if hasattr(self, "_bl_mapper_cache_status_label"):
            self._bl_mapper_cache_status_label.setVisible(is_maps)
        if is_bs:
            set_placeholder(self._search_edit, "Filter loaded BeatSaver rows by song / author / mapper...", "BeatSaver の行を曲名・作者・マッパーで絞り込み...")
            set_tooltip(
                self._search_edit,
                "Filter the loaded BeatSaver list. Set the Load Query in the BeatSaver row below.",
                "読み込み後の BeatSaver 一覧を絞り込みます。読み込み時の検索語は下の「BeatSaver の読み込み:」の行で指定します",
            )
        else:
            set_placeholder(self._search_edit, "Filter loaded rows by song / author / mapper...", "曲名・作者・マッパーで絞り込み...")
            set_tooltip(
                self._search_edit,
                "Filter the loaded list. Separate keywords with spaces to match all of them.",
                "読み込み後の一覧を絞り込みます。スペースで区切ると、複数のキーワードで AND 検索ができます",
            )
        self._update_table_visual_mode()

    def _column_service(self, screen):
        if screen == "maps":
            return ""
        if self._snapshot_source_key == "open":
            if self._svc_combo.currentData() == "none":
                return ""
            return self._current_snapshot_service_name()
        return {"ss": "scoresaber", "bl": "beatleader", "acc": "accsaber_reloaded",
                "acc_rl": "accsaber_reloaded"}.get(self._snapshot_source_key, "scoresaber")

    def _column_key(self, screen):
        return f"{screen}:{self._column_service(screen)}"

    def _column_choices(self, key, service=None):
        if service is None:
            service = self._column_service(key)
        allowed = {*_GENERAL_COLUMNS, _COL_MOD, *_BS_COLUMNS, *_METRIC_COLUMNS.values()}
        if key != "maps":
            allowed.difference_update((_COL_ONECLICK, _COL_DELETE))
        if not service or service == "scoresaber":
            allowed.update(_SS_COLUMNS)
        if not service or service == "beatleader":
            allowed.update(_BL_COLUMNS)
            if key == "maps":
                allowed.difference_update((_COL_BL_PLAYED, _COL_BL_WATCHED))
            else:
                allowed.difference_update((_COL_BL_MAPS_PLAYED, _COL_BL_MAPS_WATCHED))
        if not service or service == "accsaber_reloaded":
            allowed.update(_RL_COLUMNS)
            if not service:
                allowed.discard(_COL_FC)  # AccSaber の FC は単独表示のときだけ
        return [col for col in _DEFAULT_COLUMN_ORDER if col in allowed]

    def _column_groups(self):
        """左から右へ、各段は上から下へ一覧と同じ順に配置する。"""
        return (
            ((("General", "基本"), (*_GENERAL_COLUMNS, _COL_MOD)), (("BeatSaver", "BeatSaver"), _BS_COLUMNS)),
            ((("ScoreSaber", "ScoreSaber"), _SS_COLUMNS),),
            ((("BeatLeader", "BeatLeader"), _BL_COLUMNS),),
            ((("AccSaber Reloaded", "AccSaber Reloaded"), _RL_COLUMNS),),
            ((("Metrics", "譜面情報"), tuple(_METRIC_COLUMNS.values())),),
        )

    def _column_choice_label(self, col: int) -> str:
        """表示項目の画面の項目名。一覧の見出しと同じ表記にする（サービス名はジャンルの見出しに出る）。"""
        return self._table.horizontalHeaderItem(col).text()

    def _choose_columns(self):
        key = "maps" if self._is_maps_tab() else "snapshot"
        profile = self._column_key(key)
        dialog = QDialog(self)
        set_window_title(dialog, "Columns", "表示項目")
        layout = QVBoxLayout(dialog)
        columns = QHBoxLayout()
        layout.addLayout(columns)
        checks = {}
        choices = self._column_choices(key)
        for stack in self._column_groups():
            stack_layout = None
            for (title, title_ja), cols in stack:
                cols = [col for col in cols if col in choices]
                if not cols:
                    continue
                if stack_layout is None:
                    stack_layout = QVBoxLayout()
                    columns.addLayout(stack_layout)
                box = QGroupBox(ui_text(title, title_ja))
                box_layout = QVBoxLayout(box)
                # 見出しが先頭の項目に詰まらないようにし、長い見出しが切れない幅を確保する
                margins = box_layout.contentsMargins()
                margins.setTop(margins.top() + box.fontMetrics().height() // 2)
                box_layout.setContentsMargins(margins)
                box.setMinimumWidth(box.fontMetrics().horizontalAdvance(box.title()) + 40)
                for col in cols:
                    check = checks[col] = QCheckBox(self._column_choice_label(col))
                    check.setProperty("column", col)
                    check.setChecked(not self._table.isColumnHidden(col))
                    box_layout.addWidget(check)
                stack_layout.addWidget(box)
            if stack_layout is not None:
                stack_layout.addStretch()
        layout.addWidget(make_label("Misses include bad cuts. FC requires a recorded full combo for that service.",
                                    "Miss の列は、Miss とバッドカットを合計した数です。\nFC は各サービスに達成記録がある場合に表示します。"))
        buttons = QDialogButtonBox(QDialogButtonBox.StandardButton.Save | QDialogButtonBox.StandardButton.Cancel)
        localize_button_box(buttons)
        reset = buttons.addButton(ui_text("Defaults", "初期表示に戻す"), QDialogButtonBox.ButtonRole.ResetRole)
        reset.clicked.connect(lambda: dialog.done(2))
        buttons.accepted.connect(dialog.accept)
        buttons.rejected.connect(dialog.reject)
        layout.addWidget(buttons)
        def validate():
            buttons.button(QDialogButtonBox.StandardButton.Save).setEnabled(any(c.isChecked() for c in checks.values()))
        for check in checks.values():
            check.toggled.connect(validate)
        result = dialog.exec()
        dialog.deleteLater()
        if not result:
            return
        if result == 2:
            self._visible_columns.pop(profile, None)
            self._column_orders.pop(profile, None)
            self._apply_default_column_order(self._table)
            if key == "snapshot":
                # 変更した列幅が残ると、初期表示の列が収まらず横スクロールが出る
                self._apply_default_snapshot_widths()
        else:
            self._visible_columns[profile] = [col for col, check in checks.items() if check.isChecked()]
        self._update_table_visual_mode()
        if not (key == "snapshot" and self._snapshot_columns_pending) and any(
            not self._table.isColumnHidden(c) for c in (*range(_STATS_START, _STATS_END), *_FC_COLUMNS.values())
        ):
            self._refill_table(self._table, details_only=True)
        self._hydrate_visible_row_widgets(self._table)
        self._queue_beatsaver_cache_for_shown_columns(key, self._all_entries)
        self._save_window_state()

    def _shown_columns(self, screen, service):
        """一覧に表示する列。表示項目を選んでいない画面では既定の列を返す。"""
        is_bs = self._rb_bs.isChecked()
        is_maps = screen == "maps"
        allowed = set(self._column_choices(screen, service))
        visible = allowed.intersection(self._visible_columns.get(self._column_key(screen), ()))
        if not visible:
            visible.update((_COL_STATUS, _COL_SONG, _COL_MEMO, _COL_SOURCE_DATE, _COL_DURATION,
                            _COL_DIFF, _COL_MODE, _COL_MAPPER))
            if is_bs or not is_maps:
                visible.add(_COL_COVER)
            if service:
                visible.update(self._visible_snapshot_service_columns()[service])
            elif is_bs:
                visible.update((_COL_ONECLICK, _COL_DELETE, _COL_BS_RATE, _COL_BS_UPVOTES, _COL_BS_DOWNVOTES))
            else:
                visible.update(self._visible_snapshot_service_columns().get(self._current_snapshot_service_name(), ()))
            if is_maps:
                visible.update(_METRIC_COLUMNS.values())
                visible.update((_COL_BL_MAPPER_PLAYED, _COL_BL_MAPS_PLAYED))
            else:
                if service != "accsaber_reloaded":
                    visible.add(_COL_MOD)
                if service:
                    visible.add(_FC_COLUMNS[service])
                else:
                    visible.update((_FC_COLUMNS["scoresaber"], _FC_COLUMNS["beatleader"]))
                shown_service = service or self._current_snapshot_service_name()
                visible.add(_STATS_START + list(_SCORE_SERVICES).index(shown_service))
                visible.update(_METRIC_COLUMNS.values())
                if service not in ("scoresaber", "beatleader"):
                    # AccSaber（Category と Cmplx がある）とサービスを選んでいない Open（FC が 2 列ある）は、
                    # BPM まで表示すると既定の幅に収まらない
                    visible.discard(_METRIC_COLUMNS["bpm"])
        return visible & allowed

    def _update_table_visual_mode(self) -> None:
        """現在ソースとタブに応じて一覧テーブルの表示列を切り替える。"""
        is_maps = self._is_maps_tab()
        if is_maps != (self._table is self._maps_table):
            return  # タブ変更のシグナル中。テーブルの切り替え後に再適用する。
        screen = "maps" if is_maps else "snapshot"
        service = self._column_service(screen)
        if is_maps:
            self._setWindowTitle_source(SOURCE_BS)
        elif self._snapshot_source_key == "open":
            path = self._open_edit.text().strip()
            self._setWindowTitle_source(f"Open: {Path(path).name}" if path else SOURCE_OPEN)
        else:
            self._setWindowTitle_source({"scoresaber": SOURCE_SS, "beatleader": SOURCE_BL,
                                         "accsaber_reloaded": SOURCE_ACC_RL}[service])
        visible = self._shown_columns(screen, service)
        table = self._table
        profile = self._column_key(screen)
        if table._column_profile != profile:
            self._remember_column_order(table)
            table._column_profile = profile
            self._apply_column_order(table, self._column_orders.get(profile, _DEFAULT_COLUMN_ORDER))
        previous = getattr(table, "_score_service", None)
        table._score_service = service
        if hasattr(self, "_chart_timer"):
            self._clear_chart_queue()
            self._chart_timer.start(200)
        # 右端の余白が、表示切り替え後に通常の列幅として残らないようにする。
        header = table.horizontalHeader()
        if any(table.isColumnHidden(c) == (c in visible) for c in range(_COL_COUNT)):
            header.setStretchLastSection(False)
            for col in range(_COL_COUNT):
                if not table.isColumnHidden(col):
                    table._saved_widths[col] = table.columnWidth(col)
                table.setColumnHidden(col, col not in visible)
            header.setStretchLastSection(True)
        self._update_star_delta_column(table)
        self._table.setItemDelegateForColumn(_COL_BS_RATE, self._maps_rate_delegate)
        if previous is not None and previous != service:
            if self._all_entries and not all(cb.isChecked() for cb in (self._cb_sts_cleared, self._cb_sts_nf, self._cb_sts_unplayed)):
                self._apply_filter()
            elif table.rowCount() and table.item(0, _COL_SONG) is not None:
                self._refill_table(table, details_only=True)
        # FC・Miss で並べたままサービスを切り替えたら、非表示の列ではなく表示中のサービスの列で並べる。
        header = self._table.horizontalHeader()
        col = header.sortIndicatorSection()
        if previous not in (None, service) and service in _FC_COLUMNS and self._table.isColumnHidden(col):
            miss = {name: _STATS_START + i for i, name in enumerate(_SCORE_SERVICES)}
            for columns in (_FC_COLUMNS, miss):
                if col in columns.values():
                    header.setSortIndicator(columns[service], header.sortIndicatorOrder())
                    self._update_sort_label()
                    break

    def _on_svc_combo_changed(self) -> None:
        """サービスコンボ変更時に Filter/Export UI とテーブルヘッダを更新する。"""
        self._update_filter_export_ui()
        self._update_score_headers()

    def _update_score_headers(self) -> None:
        """ソースに応じて Date 列とサービス別ヘッダの表示を更新する。"""
        if not hasattr(self, "_table"):
            return
        if self._is_maps_tab():
            date_label = "Published"
        elif self._rb_ss.isChecked():
            date_label = "Ranked"
        elif self._rb_bl.isChecked():
            date_label = "Ranked"
        elif self._rb_acc_rl.isChecked():
            date_label = "Ranked"
        elif self._rb_bs.isChecked():
            date_label = "Published"
        else:
            date_label = "Date"

        self._set_table_header_item(_COL_SOURCE_DATE, date_label)
        self._update_star_delta_header(self._table)

        self._rb_ss.setText(f"{SOURCE_SS} ({ss_realm.LABELS[self._snapshot_pp_mode]})")
        ss_label = ss_realm.LABELS[ss_realm.PPV2 if self._is_maps_tab() else self._snapshot_pp_mode]
        ss_icon = RESOURCES_DIR / "scoresaber_logo.svg"
        bl_icon = RESOURCES_DIR / "beatleader_logo.webp"
        acc_icon = RESOURCES_DIR / "asssaber_logo.webp"
        miss_icons = {"SS": ss_icon, "BL": bl_icon, "AccSaber": acc_icon}
        for service, col in _FC_COLUMNS.items():
            self._set_table_header_item(col, "FC", miss_icons[_SCORE_SERVICES[service]])
        for col, (service, _, label, ja) in enumerate(_STATS_COLUMNS, _STATS_START):
            self._set_table_header_item(col, _MISS_HEADER, miss_icons[service], tooltip=(label, ja))
        for col, text in [
            (_COL_SS_PLAYED, "Played"), (_COL_SS_RANK, "Rank"), (_COL_SS_STARS, "★"), (_COL_SS_ACC, "Acc %"), (_COL_SS_PP, "PP"),
        ]:
            self._set_table_header_item(col, text, ss_icon, tooltip=(
                f"{text} (ScoreSaber {ss_label})",
                f"{_HEADER_TOOLTIP_JA.get(text, text)}（ScoreSaber {ss_label}）",
            ))
        for col, text in [
            (_COL_BL_PLAYED, "Played"), (_COL_BL_RANK, "Rank"), (_COL_BL_STARS, "★"), (_COL_BL_ACC, "Acc %"), (_COL_BL_PP, "PP"),
            (_COL_BL_MAPS_PLAYED, "Played"),
        ]:
            self._set_table_header_item(col, text, bl_icon)
        bs_icon = RESOURCES_DIR / "beatsaver_logo.png"
        for col, text, tip in [
            (_COL_BS_RATE, "Rating", "Rating"), (_COL_BS_UPVOTES, "⇧", "Upvotes"), (_COL_BS_DOWNVOTES, "⇩", "Downvotes"),
        ]:
            self._set_table_header_item(col, text, bs_icon, tooltip=(f"BeatSaver {tip}", f"BeatSaver {tip}"))
        # 👀 列は ToolTip を "Watched" にする
        self._set_table_header_item(_COL_BL_WATCHED, "👀", bl_icon, tooltip=("Watched", "視聴回数"))
        self._set_table_header_item(_COL_BL_MAPS_WATCHED, "👀", bl_icon, tooltip=("Watched", "視聴回数"))
        self._set_table_header_item(_COL_BL_MAPPER_PLAYED, "MP", bl_icon,
                                    tooltip=("Mapper Played", "Mapper ごとのプレイ済みマップ数"))
        for col, text in [
            (_COL_ACC_PLAYED, "Played"), (_COL_ACC_CAT, "Category"), (_COL_ACC_COMPLEXITY, "Cmplx"), (_COL_ACC_ACC, "Acc %"), (_COL_ACC_AP, "AP"), (_COL_ACC_RANK, "Rank"),
        ]:
            self._set_table_header_item(col, text, acc_icon)
        for col, text in [
            (_COL_RL_PLAYED, "Played"), (_COL_RL_CAT, "Category"), (_COL_RL_COMPLEXITY, "Cmplx"), (_COL_RL_ACC, "Acc %"), (_COL_RL_AP, "AP"), (_COL_RL_RANK, "Rank"),
        ]:
            self._set_table_header_item(col, text, acc_icon)

    def _current_sort_mode(self) -> str:
        """テーブルヘッダの現在のソート状態から sort_mode を返す。"""
        col = self._table.horizontalHeader().sortIndicatorSection()
        order = self._table.horizontalHeader().sortIndicatorOrder()
        is_desc = (order == Qt.SortOrder.DescendingOrder)
        if col == _STAR_DELTA_COL:
            return "reweight_desc" if is_desc else "reweight_asc"
        if col == _COL_STATUS:
            return "status_desc" if is_desc else "status_asc"
        if col == _COL_SONG:
            return "song_desc" if is_desc else "song_asc"
        if col == _COL_MEMO:
            return "memo_desc" if is_desc else "memo_asc"
        if col == _COL_SOURCE_DATE:
            return "date_desc" if is_desc else "date_asc"
        if col == _COL_DURATION:
            return "duration_desc" if is_desc else "duration_asc"
        if col == _COL_SS_PLAYED:
            return "ss_played_desc" if is_desc else "ss_played_asc"
        if col == _COL_SS_RANK:
            return "ss_rank_high" if is_desc else "ss_rank_low"
        if col == _COL_SS_STARS:
            return "ss_star_desc" if is_desc else "ss_star_asc"
        if col == _COL_SS_ACC:
            return "ss_acc_high" if is_desc else "ss_acc_low"
        if col == _COL_SS_PP:
            return "ss_pp_high" if is_desc else "ss_pp_low"
        if col == _COL_BL_PLAYED:
            return "bl_played_desc" if is_desc else "bl_played_asc"
        if col == _COL_BL_RANK:
            return "bl_rank_high" if is_desc else "bl_rank_low"
        if col == _COL_BL_STARS:
            return "bl_star_desc" if is_desc else "bl_star_asc"
        if col == _COL_BL_ACC:
            return "bl_acc_high" if is_desc else "bl_acc_low"
        if col == _COL_BL_PP:
            return "bl_pp_high" if is_desc else "bl_pp_low"
        if col == _COL_BL_WATCHED:
            return "bl_watched_desc" if is_desc else "bl_watched_asc"
        if col == _COL_BL_MAPPER_PLAYED:
            return "bl_mapper_played_desc" if is_desc else "bl_mapper_played_asc"
        if col == _COL_BL_MAPS_PLAYED:
            return "bl_maps_played_desc" if is_desc else "bl_maps_played_asc"
        if col == _COL_BL_MAPS_WATCHED:
            return "bl_maps_watched_desc" if is_desc else "bl_maps_watched_asc"
        if col == _COL_ACC_PLAYED:
            return "acc_played_desc" if is_desc else "acc_played_asc"
        if col == _COL_DIFF:
            return "diff_desc" if is_desc else "diff_asc"
        if col == _COL_MODE:
            return "mode_desc" if is_desc else "mode_asc"
        if col == _COL_ACC_CAT:
            return "acc_cat_desc" if is_desc else "acc_cat_asc"
        if col == _COL_ACC_COMPLEXITY:
            return "acc_complexity_desc" if is_desc else "acc_complexity_asc"
        if col == _COL_ACC_ACC:
            return "accsvc_acc_high" if is_desc else "accsvc_acc_low"
        if col == _COL_ACC_AP:
            return "acc_ap_high" if is_desc else "acc_ap_low"
        if col == _COL_ACC_RANK:
            return "acc_rank_high" if is_desc else "acc_rank_low"
        if col == _COL_RL_PLAYED:
            return "rl_played_desc" if is_desc else "rl_played_asc"
        if col == _COL_RL_CAT:
            return "rl_cat_desc" if is_desc else "rl_cat_asc"
        if col == _COL_RL_COMPLEXITY:
            return "rl_complexity_desc" if is_desc else "rl_complexity_asc"
        if col == _COL_RL_ACC:
            return "rl_acc_high" if is_desc else "rl_acc_low"
        if col == _COL_RL_AP:
            return "rl_ap_high" if is_desc else "rl_ap_low"
        if col == _COL_RL_RANK:
            return "rl_rank_high" if is_desc else "rl_rank_low"
        if col == _COL_BS_RATE:
            return "bs_rate_high" if is_desc else "bs_rate_low"
        if col == _COL_BS_UPVOTES:
            return "bs_upvotes_high" if is_desc else "bs_upvotes_low"
        if col == _COL_BS_DOWNVOTES:
            return "bs_downvotes_high" if is_desc else "bs_downvotes_low"
        if col == _COL_MAPPER:
            return "mapper_desc" if is_desc else "mapper_asc"
        if col == _COL_AUTHOR:
            return "author_desc" if is_desc else "author_asc"
        for prefix, extra_col in _EXTRA_SORT_COLUMNS.items():
            if col == extra_col:
                return f"{prefix}_desc" if is_desc else f"{prefix}_asc"
        if col < 0 and self._rb_open.isChecked():
            # Open モードで並べ替えを選んでいないときは、プレイリストの曲順のまま出す
            return "playlist_order"
        return "ss_star_asc"

    def _make_export_tag(self) -> str:
        """現在のフィルタ・ソート・検索状態を反映したファイル名タグを返す。

        例: "unplayed_star3-8_pp_high" / "cleared+nf_q_boss_pp_high"
        ScoreSaber の一覧を PPv3 で読み込んでいるときだけ、先頭に PPv3 を付ける。
        """
        parts: List[str] = []
        if (
            not self._is_maps_tab()
            and self._snapshot_loaded_source_key == "ss"
            and self._snapshot_pp_mode == ss_realm.PPV3
        ):
            parts.append(ss_realm.LABELS[ss_realm.PPV3])

        # ステータス
        status_tag = _status_filter_tag(
            self._cb_sts_cleared.isChecked(),
            self._cb_sts_nf.isChecked(),
            self._cb_sts_unplayed.isChecked(),
            self._cb_sts_queued.isChecked(),
        )
        if status_tag is not None:
            parts.append(status_tag)

        # 検索テキスト
        search = self._search_edit.text().strip()
        if search:
            # ファイル名に使えない文字を除く（Batch 側と同じ）。"a/b" はエラー、"re:zero" は NTFS の
            # 代替データストリームに書かれてファイルが見えなくなっていた。
            safe = re.sub(r'[\\/:*?"<>|]', '', search).strip().replace(" ", "-")[:20]
            if safe:
                parts.append(f"q_{safe}")

        # メモの検索テキスト（Song と同じ安全化）
        memo_search = self._memo_search_edit.text().strip()
        if memo_search:
            safe = re.sub(r'[\\/:*?"<>|]', '', memo_search).strip().replace(" ", "-")[:20]
            if safe:
                parts.append(f"memo_{safe}")

        # ★レンジ
        s_min = self._star_min.value()
        s_max = self._star_max.value()
        if s_min > 0.0 or s_max < 20.0:
            # 範囲の境界は値そのまま出す（Batch 側と同じ :g）。切り捨てると 3.5〜8.5 が "star3-8" になる。
            parts.append(f"star{s_min:g}-{s_max:g}")

        # AccSaber / AccSaber RL カテゴリ
        if self._rb_acc_rl.isChecked():
            cat_parts: List[str] = []
            if self._cb_cat_true.isChecked():
                cat_parts.append("T")
            if self._cb_cat_standard.isChecked():
                cat_parts.append("S")
            if self._cb_cat_tech.isChecked():
                cat_parts.append("Tc")
            if len(cat_parts) < 3:
                parts.append("+".join(cat_parts) if cat_parts else "nocat")

        # ソート
        sort_mode = self._current_sort_mode()
        _sort_tags = {
            "star_asc": "star_asc", "star_desc": "star_desc",
            "date_desc": "date_desc", "date_asc": "date_asc",
            "duration_desc": "duration_desc", "duration_asc": "duration_asc",
            "bl_watched_desc": "bl_watched_desc", "bl_watched_asc": "bl_watched_asc",
            "bl_mapper_played_desc": "bl_mapper_played_desc", "bl_mapper_played_asc": "bl_mapper_played_asc",
            "bl_maps_played_desc": "bl_maps_played_desc", "bl_maps_played_asc": "bl_maps_played_asc",
            "bl_maps_watched_desc": "bl_maps_watched_desc", "bl_maps_watched_asc": "bl_maps_watched_asc",
            "playtime_desc": "playtime_desc", "playtime_asc": "playtime_asc",
            "pp_high": "pp_desc", "pp_low": "pp_asc",
            "ap_high": "ap_desc", "ap_low": "ap_asc",
            "acc_high": "acc_desc", "acc_low": "acc_asc",
            "rank_low": "rank_asc", "rank_high": "rank_desc",
            "bs_rate_high": "rate_desc", "bs_rate_low": "rate_asc",
            "bs_upvotes_high": "upvotes_desc", "bs_upvotes_low": "upvotes_asc",
            "bs_downvotes_high": "downvotes_desc", "bs_downvotes_low": "downvotes_asc",
            "fc_desc": "fc_desc", "fc_asc": "fc_asc",
            "status_desc": "status_desc", "status_asc": "status_asc",
            "song_desc": "song_desc", "song_asc": "song_asc",
            "diff_desc": "diff_desc", "diff_asc": "diff_asc",
            "mode_desc": "mode_desc", "mode_asc": "mode_asc",
            "cat_desc": "cat_desc", "cat_asc": "cat_asc",
            "mapper_desc": "mapper_desc", "mapper_asc": "mapper_asc",
            "author_desc": "author_desc", "author_asc": "author_asc",
        }
        parts.append(_sort_tags.get(sort_mode, sort_mode))

        return "_".join(parts) if parts else "all"

    def _update_sort_label(self) -> None:
        """Export エリアのソート表示ラベルを現在のテーブルソート状態に合わせて更新する。"""
        col = self._table.horizontalHeader().sortIndicatorSection()
        order = self._table.horizontalHeader().sortIndicatorOrder()
        is_desc = (order == Qt.SortOrder.DescendingOrder)
        col_name = _STAR_DELTA_HEADER if col == _STAR_DELTA_COL else _COL_LABELS[col] if 0 <= col < len(_COL_LABELS) else "?"
        arrow = "↓" if is_desc else "↑"
        self._sort_label.setText(f"{col_name} {arrow}")

    def _on_header_clicked(self, _col: int) -> None:
        """ヘッダクリック後にソート表示ラベルを更新する。"""
        self._set_current_tab_sort_mode(self._current_sort_mode())
        self._update_sort_label()
        self._save_window_state()

    def _browse_bplist(self) -> None:
        """Open 用の .bplist / .json を選択し、必要ならサービスも推定設定する。"""
        # 前回のエクスポート先または開いたファイルのディレクトリを初期フォルダにする
        current = self._open_edit.text().strip()
        init_dir = str(Path(current).parent) if current and Path(current).exists() else self._export_dir
        path, _ = QFileDialog.getOpenFileName(
            self, "Open bplist file", init_dir,
            "Playlist files (*.bplist *.json);;BeatSaber Playlist (*.bplist);;JSON (*.json);;All files (*)"
        )
        if path:
            self._open_edit.setText(path)
            self._save_export_dir(str(Path(path).parent))
            # ファイル名の先頭でサービスを自動選択
            stem = Path(path).stem.lower()
            if stem.startswith("ss"):
                svc = "scoresaber"
            elif stem.startswith("bl"):
                svc = "beatleader"
            elif stem.startswith("rl") or stem.startswith("accsaber") or stem.startswith("as_"):
                svc = "accsaber_rl"
            else:
                svc = None
            if svc is not None:
                idx = self._svc_combo.findData(svc)
                if idx >= 0:
                    self._svc_combo.setCurrentIndex(idx)

    def _reset_filters(self) -> None:
        """検索・星・Status などのフィルタ UI を現在タブ向け既定値へ戻す。"""
        widgets = [
            self._search_edit,
            self._memo_search_edit,
            self._star_min,
            self._star_max,
            self._bs_filter_min_rating,
            self._bs_filter_min_votes,
            self._mapper_played_filter_slider,
            self._mapper_played_filter_value,
            self._cb_sts_cleared,
            self._cb_sts_nf,
            self._cb_sts_unplayed,
            self._cb_sts_queued,
            self._cb_bs_not_downloaded,
            self._cb_bs_downloaded,
            self._cb_top_diff_only,
            self._cb_cat_true,
            self._cb_cat_standard,
            self._cb_cat_tech,
        ]
        for widget in widgets:
            widget.blockSignals(True)
        try:
            self._search_edit.clear()
            self._memo_search_edit.clear()
            self._star_min.setValue(0.0)
            self._star_max.setValue(20.0)
            self._set_bs_rating_value(50)
            self._set_bs_votes_value(0)
            self._mapper_played_filter_slider.setValue(0)
            self._mapper_played_filter_value.setValue(0)
            self._cb_sts_cleared.setChecked(True)
            self._cb_sts_nf.setChecked(True)
            self._cb_sts_unplayed.setChecked(True)
            self._cb_sts_queued.setChecked(False)
            self._cb_bs_not_downloaded.setChecked(True)
            self._cb_bs_downloaded.setChecked(True)
            default_highest = self._highest_diff_only_default_for_tab()
            self._set_highest_diff_only_for_tab(default_highest)
            self._cb_top_diff_only.setChecked(default_highest)
            self._cb_cat_true.setChecked(True)
            self._cb_cat_standard.setChecked(True)
            self._cb_cat_tech.setChecked(True)
        finally:
            for widget in widgets:
                widget.blockSignals(False)

    def _on_reset_filters_clicked(self) -> None:
        """Reset ボタン押下時にフィルタを初期化して再適用する。"""
        self._reset_filters()
        self._apply_filter()

    def _mark_load_time(self) -> None:
        """最後に読み込んだ日時（Maps タブでは検索した日時）の表示を現在時刻にする。"""
        if self._is_maps_tab():
            load_text = f"Last Searched: {datetime.now().strftime('%Y/%m/%d %H:%M:%S')}"
            self._maps_last_load_text = load_text
        else:
            load_text = f"Last Loaded: {datetime.now().strftime('%Y/%m/%d %H:%M:%S')}"
            self._snapshot_last_load_text = load_text
        self._show_last_load_text(load_text)

    def _on_load_clicked(self) -> None:
        """Load / Search ボタン押下時に日時表示を更新して読み込みを開始する。"""
        self._mark_load_time()
        self._load_data()

    # ──────────────────────────────────────────────────────────────────────────
    # データ読み込み
    # ──────────────────────────────────────────────────────────────────────────

    def _load_data(self, reset_filters: bool = True) -> None:
        """選択されたソースに応じてマップデータを読み込む。"""
        self._btn_load.setEnabled(False)
        self._installed_beatsaber_dir = ""
        self._reset_beatsaver_cache_status()
        self._load_generation += 1
        load_generation = self._load_generation
        self._pending_load_source_key = self._current_source_key()
        self._pending_load_maps_tab = self._is_maps_tab()
        # Maps タブ（Search）はモーダルにせず、ステータスバー埋め込みの進捗にする。
        self._inline_progress_active = self._pending_load_maps_tab
        worker_fn = None
        pending_title = ""
        pending_open_path: Optional[Path] = None
        pending_open_service = ""
        beatsaver_opts = None

        steam_id = self._steam_id
        pp_mode = ss_realm.load_mode()
        # 読み込み中にファイルが更新された場合に次のリンクで読み込み直すよう、読み始める前の署名を記録する
        self._pending_load_signature = _snapshot_data_signature(steam_id)

        if self._rb_ss.isChecked():
            pending_title = SOURCE_SS
            worker_fn = lambda sig: self._run_load_ss(sig, steam_id, pp_mode)

        elif self._rb_bl.isChecked():
            pending_title = SOURCE_BL
            worker_fn = lambda sig: self._run_load_bl(sig, steam_id, pp_mode)

        elif self._rb_acc_rl.isChecked():
            pending_title = SOURCE_ACC_RL
            worker_fn = lambda sig: self._run_load_acc_rl(sig, steam_id, "all", pp_mode)

        elif self._rb_bs.isChecked():
            pending_title = SOURCE_BS
            beatsaver_opts = {
                "query": self._bs_query_edit.text().strip(),
                "date_mode": self._current_bs_date_mode(),
                "max_maps": self._bs_max_maps.value(),
                "days": self._bs_days.value(),
                "from_date": self._bs_from_date.date().toString("yyyy-MM-dd"),
                "to_date": self._bs_to_date.date().toString("yyyy-MM-dd"),
                "min_rating": self._bs_min_rating.value(),
                "min_votes": self._bs_min_votes.value(),
                "unranked_only": self._cb_bs_unranked.isChecked(),
                "exclude_ai": self._cb_bs_no_ai.isChecked(),
            }
            worker_fn = lambda sig, opts=beatsaver_opts, gen=load_generation: self._run_load_beatsaver(sig, steam_id, opts, gen)

        elif self._rb_open.isChecked():
            file_path_str = self._open_edit.text().strip()
            if not file_path_str:
                QMessageBox.warning(self, _OPEN_PLAYLIST_TITLE(), ui_text("Please specify a .bplist or .json file.", ".bplist か .json のファイルを指定してください。"))
                self._btn_load.setEnabled(True)
                return
            pending_open_path = Path(file_path_str)
            if not pending_open_path.exists():
                QMessageBox.warning(self, _OPEN_PLAYLIST_TITLE(), ui_text("File not found:\n", "ファイルがありません:\n") + str(pending_open_path))
                self._btn_load.setEnabled(True)
                return
            if pending_open_path.suffix.lower() not in (".bplist", ".json"):
                QMessageBox.warning(self, _OPEN_PLAYLIST_TITLE(), ui_text("Unsupported file type. Please open a .bplist or .json file.", "開けない種類のファイルです。.bplist か .json のファイルを開いてください。"))
                self._btn_load.setEnabled(True)
                return
            pending_open_service = str(self._svc_combo.currentData() or "none")
            pending_title = f"Open: {pending_open_path.name}"
            if pending_open_service == "accsaber_rl":
                worker_fn = lambda sig, bp=pending_open_path: self._run_load_open_rl(sig, bp, steam_id, pp_mode)
            else:
                worker_fn = lambda sig, bp=pending_open_path, sv=pending_open_service: self._run_load_open(sig, bp, sv, steam_id, pp_mode)

        if worker_fn is None:
            self._btn_load.setEnabled(True)
            return

        prep_steps = 4
        self._update_load_progress_dialog(0, prep_steps, ui_text("Preparing load... 0%", "読み込みの準備中... 0%"))
        # 絞り込みを既定値に戻すと一覧を描き直すため、捨てる前の一覧を先に空にする
        self._all_entries = []
        self._filtered = []
        self._render_jobs.pop(self._table, None)
        self._table.setRowCount(0)
        if reset_filters and not self._rb_bs.isChecked():
            self._reset_filters()
        self._update_load_progress_dialog(1, prep_steps, ui_text("Preparing load... 25%", "読み込みの準備中... 25%"))
        self._sync_active_table_state()
        if not self._pending_load_maps_tab:
            self._pending_load_open = (pending_open_path, pending_open_service) if pending_open_path is not None else None
            self._snapshot_columns_pending = False
            self._snapshot_columns_failed = False
            self._save_state_after_fill = False
            self._snapshot_refilter_needed = False
            # 裏で更新中の前の一覧が、これから読み込む一覧を上書きしないようにする
            self._snapshot_restore_generation += 1
            self._snapshot_refresh_mode = None
            self._update_columns_status()
            self._snapshot_pp_mode = pp_mode
            self._update_score_headers()
        self._update_load_progress_dialog(2, prep_steps, ui_text("Preparing load... 50%", "読み込みの準備中... 50%"))
        self._clear_preview()
        self._update_load_progress_dialog(3, prep_steps, ui_text("Preparing load... 75%", "読み込みの準備中... 75%"))
        self._setWindowTitle_source(pending_title)
        if pending_open_path is not None and pending_open_service == "accsaber_rl":
            self._open_bplist_path = pending_open_path
        self._update_load_progress_dialog(4, prep_steps, ui_text("Preparing load... 100%", "読み込みの準備中... 100%"))
        self._start_async_load(worker_fn)

    def _show_load_progress_dialog(self, label: str = "") -> None:
        """共通のロード進捗表示（モーダルダイアログ or ステータスバー埋め込み）を出す。"""
        label = label or ui_text("Loading...", "読み込み中...")
        if self._inline_progress_active:
            self._inline_progress_label.setText(label)
            self._inline_progress_label.setVisible(True)
            self._inline_progress_bar.setVisible(True)
            self._inline_progress_cancel.setVisible(True)
            return
        dlg = self._progress_dlg
        if dlg is not None:
            dlg.setLabelText(label)
            dlg.show()
            QApplication.processEvents()
            return
        dlg = QProgressDialog(label, ui_text("Cancel", "キャンセル"), 0, 0, self)
        dlg.setWindowTitle(ui_text("Loading", "読み込み中"))
        dlg.setMinimumWidth(340)
        dlg.setWindowModality(Qt.WindowModality.ApplicationModal)
        dlg.setAutoClose(False)
        dlg.setAutoReset(False)
        dlg.show()
        self._progress_dlg = dlg
        QApplication.processEvents()

    def _close_load_progress_dialog(self) -> None:
        """表示中のロード進捗表示を閉じる。"""
        if self._inline_progress_active:
            self._inline_progress_active = False
            self._inline_progress_bar.setVisible(False)
            self._inline_progress_label.setVisible(False)
            self._inline_progress_cancel.setVisible(False)
            # 埋め込み中に無効化していたタブ切替を戻す。
            self._source_tabs.tabBar().setEnabled(True)
        dlg = self._progress_dlg
        self._progress_dlg = None
        if dlg is not None:
            dlg.close()

    def _update_load_progress_dialog(self, done: int, total: int, label: str) -> None:
        """ロード進捗表示の値と文言を更新する。"""
        self._show_load_progress_dialog(label)
        if self._inline_progress_active:
            bar = self._inline_progress_bar
            bar.setRange(0, max(1, total))
            bar.setValue(max(0, min(done, total)))
            self._inline_progress_label.setText(label)
            return
        dlg = self._progress_dlg
        if dlg is None:
            return
        dlg.setRange(0, max(1, total))
        dlg.setValue(max(0, min(done, total)))
        dlg.setLabelText(label)
        QApplication.processEvents()

    def _cancel_inline_load(self) -> None:
        """ステータスバー埋め込み進捗のキャンセルボタン押下時の処理。"""
        # 世代番号を進めて、以降に届く段階表示バッチ / 完了通知を無視させる。
        self._load_generation += 1
        self._close_load_progress_dialog()
        self._btn_load.setEnabled(True)

    def _start_async_load(self, worker_fn) -> None:
        """API 取得をスレッドで実行して進捗表示を出す。"""
        self._show_load_progress_dialog()
        if self._inline_progress_active:
            # 埋め込み中はタブ切替だけ止めて、それ以外の操作は許可する。
            self._source_tabs.tabBar().setEnabled(False)
            self._inline_progress_bar.setRange(0, 0)
        else:
            dlg = self._progress_dlg
            if dlg is None:
                self._btn_load.setEnabled(True)
                return
            dlg.setRange(0, 0)

        sigs = _WorkerSignals(self._load_signals, self._load_generation)

        def _task() -> None:
            try:
                worker_fn(sigs)
            except Exception as exc:  # noqa: BLE001
                sigs.error.emit(str(exc))

        t = threading.Thread(target=_task, daemon=True)

        if not self._inline_progress_active:
            def _on_cancel() -> None:
                # キャンセルボタンは UI を閉じるだけ（スレッドは自然終了を待つ）。
                # 世代番号を進めて、以降に届く段階表示バッチを無視させる。
                self._load_generation += 1
                self._close_load_progress_dialog()
                self._btn_load.setEnabled(True)

            dlg = self._progress_dlg
            if dlg is not None:
                dlg.canceled.connect(_on_cancel)
        gc_pause.pause_while(t.is_alive)
        t.start()

    def _show_bl_mapper_progress_dialog(self, label: str) -> None:
        """Mapper Played 集計用の進捗ダイアログを生成または再表示する。"""
        dlg = self._bl_mapper_stats_progress_dlg
        if dlg is not None:
            dlg.setLabelText(label)
            dlg.show()
            QApplication.processEvents()
            return
        dlg = QProgressDialog(label, ui_text("Cancel", "キャンセル"), 0, 0, self)
        dlg.setWindowTitle("BeatLeader Mapper List")
        dlg.setMinimumWidth(380)
        dlg.setWindowModality(Qt.WindowModality.ApplicationModal)
        dlg.setAutoClose(False)
        dlg.setAutoReset(False)
        dlg.show()
        self._bl_mapper_stats_progress_dlg = dlg
        QApplication.processEvents()

    def _close_bl_mapper_progress_dialog(self) -> None:
        """Mapper Played 集計用の進捗ダイアログを閉じる。"""
        dlg = self._bl_mapper_stats_progress_dlg
        self._bl_mapper_stats_progress_dlg = None
        if dlg is not None:
            dlg.close()

    def _update_bl_mapper_progress_dialog(self, done: int, total: int, label: str) -> None:
        """Mapper Played 集計ダイアログの進捗値と文言を更新する。"""
        self._show_bl_mapper_progress_dialog(label)
        dlg = self._bl_mapper_stats_progress_dlg
        if dlg is None:
            return
        dlg.setRange(0, max(1, total))
        dlg.setValue(max(0, min(done, total)))
        dlg.setLabelText(label)
        QApplication.processEvents()

    def _on_mapper_top_clicked(self) -> None:
        """Mapper List ボタン押下時にキャッシュ表示または再集計を開始する。"""
        if not self._steam_id:
            QMessageBox.information(self, "BeatLeader Mapper List", ui_text("Steam ID is not available.", "Steam ID がありません。"))
            return
        cache_data = load_bl_mapper_played_cache(self._steam_id)
        if cache_data is None:
            self._start_bl_mapper_stats_task("local")
            return
        action = show_bl_mapper_top_dialog(self, cache_data)
        if action in ("since", "full"):
            self._start_bl_mapper_stats_task(action)

    def _start_bl_mapper_stats_task(self, mode: str, *, silent: bool = False) -> None:
        """Mapper Played cache の構築・更新処理をバックグラウンドで開始する。"""
        if not self._steam_id:
            return
        labels = {
            "local": ui_text("Building mapper stats from local caches...", "保存済みのデータから Mapper の集計を作成中..."),
            "since": ui_text("Refreshing mapper stats since cache date...", "前回以降の Mapper の集計を更新中..."),
            "full": ui_text("Running full mapper stats rebuild...", "Mapper の集計をすべて再作成中..."),
        }
        self._bl_mapper_stats_silent = silent
        self._btn_mapper_top.setEnabled(False)
        if silent:
            self._update_bl_mapper_cache_status(labels.get(mode, ui_text("Updating mapper stats...", "Mapper の集計を更新中...")))
        else:
            self._show_bl_mapper_progress_dialog(labels.get(mode, ui_text("Updating mapper stats...", "Mapper の集計を更新中...")))
            dlg = self._bl_mapper_stats_progress_dlg
            if dlg is not None:
                def _on_cancel() -> None:
                    self._close_bl_mapper_progress_dialog()
                    self._btn_mapper_top.setEnabled(True)

                dlg.canceled.connect(_on_cancel)

        sigs = self._bl_mapper_stats_signals
        steam_id = self._steam_id

        def _progress(done: int, total: int, label: str) -> None:
            sigs.progress.emit(done, total, label)

        def _task() -> None:
            try:
                if mode == "local":
                    payload = build_bl_mapper_played_cache_from_local(steam_id, progress=_progress)
                else:
                    payload = refresh_bl_mapper_played_cache(steam_id, refresh_mode=mode, progress=_progress)
                sigs.finished.emit(payload, mode)
            except Exception as exc:  # noqa: BLE001
                sigs.error.emit(str(exc))

        threading.Thread(target=_task, daemon=True).start()

    def _on_bl_mapper_stats_progress(self, done: int, total: int, label: str) -> None:
        """Mapper Played 集計中の進捗をダイアログまたはステータスへ反映する。"""
        if self._bl_mapper_stats_silent:
            self._update_bl_mapper_cache_status(label)
            return
        self._update_bl_mapper_progress_dialog(done, total, label)

    def _on_bl_mapper_stats_finished(self, payload: object, mode: str) -> None:
        """Mapper Played 集計完了後にキャッシュ表示と必要な後続操作を更新する。"""
        silent = self._bl_mapper_stats_silent
        self._bl_mapper_stats_silent = False
        self._close_bl_mapper_progress_dialog()
        self._btn_mapper_top.setEnabled(bool(self._steam_id))
        if not isinstance(payload, dict):
            self._update_bl_mapper_cache_status("invalid payload")
            return
        self._update_bl_mapper_cache_status()
        # Mapper cache と一緒に BeatLeader プレイヤースコアのキャッシュも更新されるため、
        # entries へ再適用したうえで表を作り直す。これを省くと MP 列は集計前の
        # フォールバック値、Played 列は空のまま残ってしまう。
        self._refresh_after_bl_mapper_cache_update()
        if silent:
            return
        action = show_bl_mapper_top_dialog(self, payload)
        if action in ("since", "full"):
            self._start_bl_mapper_stats_task(action)

    def _refresh_after_bl_mapper_cache_update(self) -> None:
        """Mapper cache 更新後に MP / Played 列を最新のキャッシュで作り直す。

        MP 列は _refresh_table() が読み直す Mapper cache 由来、Played 列は entries
        側の値なので、entries の再適用と表の再構築の両方が必要になる。
        """
        self._refresh_maps_entries_from_player_caches()
        if self._is_maps_tab() and self._all_entries:
            self._apply_filter()

    def _on_bl_mapper_stats_error(self, message: str) -> None:
        """Mapper Played 集計失敗時に UI 状態を戻してエラーを通知する。"""
        silent = self._bl_mapper_stats_silent
        self._bl_mapper_stats_silent = False
        self._close_bl_mapper_progress_dialog()
        self._btn_mapper_top.setEnabled(bool(self._steam_id))
        short_message = message.strip() or "unknown error"
        self._update_bl_mapper_cache_status(short_message)
        if silent:
            return
        QMessageBox.warning(self, "BeatLeader Mapper List", short_message)

    def _run_load_open_rl(self, sigs: _LoadSignals, bplist_path: Path, steam_id: Optional[str], pp_mode: str) -> None:
        """open + AccSaber RL の非同期ロードタスク。"""
        def _progress(done: int, total: int, label: str) -> None:
            sigs.progress.emit(done, total, label)
        try:
            entries = load_bplist_maps(bplist_path, "accsaber_rl", steam_id, on_progress=_progress)
            sigs.finished.emit(entries)
        except Exception as exc:
            sigs.error.emit(str(exc))

    def _run_load_ss(self, sigs: _LoadSignals, steam_id: Optional[str], pp_mode: str) -> None:
        """ScoreSaber キャッシュ読み込みを非同期 worker から実行する。"""
        def _progress(done: int, total: int, label: str) -> None:
            sigs.progress.emit(done, total, label)
        try:
            _progress(0, 1, "Loading ScoreSaber cache...")
            entries = load_ss_maps(steam_id, mode=pp_mode)
            _progress(1, 1, "Done")
            sigs.finished.emit(entries)
        except Exception as exc:
            sigs.error.emit(str(exc))

    def _run_load_bl(self, sigs: _LoadSignals, steam_id: Optional[str], pp_mode: str) -> None:
        """BeatLeader キャッシュ読み込みを非同期 worker から実行する。"""
        def _progress(done: int, total: int, label: str) -> None:
            sigs.progress.emit(done, total, label)
        try:
            _progress(0, 1, "Loading BeatLeader cache...")
            entries = load_bl_maps(steam_id)
            _progress(1, 1, "Done")
            sigs.finished.emit(entries)
        except Exception as exc:
            sigs.error.emit(str(exc))

    def _run_load_open(self, sigs: _LoadSignals, bplist_path: Path, service: str, steam_id: Optional[str], pp_mode: str) -> None:
        """Open モードの .bplist / .json 読み込みを非同期 worker から実行する。"""
        def _progress(done: int, total: int, label: str) -> None:
            sigs.progress.emit(done, total, label)
        try:
            _progress(0, 1, f"Loading {bplist_path.name}...")
            entries = load_bplist_maps(bplist_path, service, steam_id, ss_mode=pp_mode)
            _progress(1, 1, "Done")
            sigs.finished.emit(entries)
        except Exception as exc:
            sigs.error.emit(str(exc))

    def _run_load_acc_rl(self, sigs: _LoadSignals, steam_id: Optional[str], category: str, pp_mode: str) -> None:
        """AccSaber Reloaded 読み込みを非同期 worker から実行する。"""
        def _progress(done: int, total: int, label: str) -> None:
            sigs.progress.emit(done, total, label)
        try:
            entries = load_accsaber_reloaded_maps(steam_id, category, on_progress=_progress, check_new_batches=False)
            sigs.finished.emit(entries)
        except Exception as exc:
            sigs.error.emit(str(exc))

    def _run_load_beatsaver(self, sigs: _LoadSignals, steam_id: Optional[str], opts: Dict[str, object], generation: int = 0) -> None:
        """BeatSaver 検索条件を解釈して Maps 用一覧を非同期読み込みする。"""
        def _progress(done: int, total: int, label: str) -> None:
            if generation == self._load_generation:
                sigs.progress.emit(done, total, label)

        def _batch(chunk: List[MapEntry]) -> None:
            sigs.batch.emit(generation, list(chunk))
        try:
            query = str(opts.get("query") or "")
            date_mode = str(opts.get("date_mode") or "days")
            max_maps_raw = opts.get("max_maps")
            days_raw = opts.get("days")
            from_date_raw = str(opts.get("from_date") or "")
            to_date_raw = str(opts.get("to_date") or "")
            min_rating_raw = opts.get("min_rating")
            min_votes_raw = opts.get("min_votes")
            max_maps = int(max_maps_raw) if isinstance(max_maps_raw, (int, float, str)) else 1000
            days = int(days_raw) if isinstance(days_raw, (int, float, str)) else 7
            if date_mode == "dates":
                from_dt = _parse_local_date_filter(from_date_raw)
                to_dt = _parse_local_date_filter(to_date_raw, end_of_day=True)
            elif date_mode == "none":
                from_dt = None
                to_dt = None
                days = 0  # load_beatsaver_maps に「日付制限なし」を伝えるフラグ
            else:
                from_dt = None
                to_dt = None
            min_rating_percent = float(min_rating_raw) if isinstance(min_rating_raw, (int, float, str)) else 0.0
            min_rating = min_rating_percent / 100.0
            min_votes = int(min_votes_raw) if isinstance(min_votes_raw, (int, float, str)) else 0
            entries = load_beatsaver_maps(
                steam_id=steam_id,
                query=query,
                days=days,
                min_rating=min_rating,
                min_votes=min_votes,
                max_maps=max_maps,
                from_dt=from_dt,
                to_dt=to_dt,
                unranked_only=bool(opts.get("unranked_only", True)),
                exclude_ai=bool(opts.get("exclude_ai", True)),
                on_progress=_progress,
                on_batch=_batch,
            )
            entries = _cache_beatsaver_meta_from_entries(entries)
            # 中止した後に始まった別の読み込みの結果として扱われないようにする
            if generation == self._load_generation:
                sigs.finished.emit(entries)
        except Exception as exc:
            if generation == self._load_generation:
                sigs.error.emit(str(exc))

    def _on_worker_signal(self, generation: int, name: str, args: tuple) -> None:
        """読み込みスレッドからの通知を受け取る。中止した・前の読み込みの遅れた通知は無視する。"""
        if generation == self._load_generation:
            getattr(self._load_signals, name).emit(*args)

    def _on_load_batch(self, generation: int, entries: List[MapEntry]) -> None:
        """段階表示: 進行中の BeatSaver 検索のページ結果を順次テーブルへ反映する。"""
        # 古い（キャンセル済み / 別の）ロード由来のバッチは無視する。
        if generation != self._load_generation:
            return
        if not self._pending_load_maps_tab or not self._is_maps_tab() or not entries:
            return
        try:
            for entry in entries:
                _apply_beatsaver_meta(entry, None)
            self._all_entries.extend(entries)
            self._apply_filter()
            self._sync_active_table_state()
            set_text(self._count_label, f"{len(self._filtered):,} maps", f"{len(self._filtered):,} マップ")
        except Exception:  # noqa: BLE001
            import traceback
            traceback.print_exc()

    def _on_load_progress(self, done: int, total: int, label: str) -> None:
        if self._inline_progress_active:
            bar = self._inline_progress_bar
            if total > 0:
                bar.setMaximum(total)
                bar.setValue(done)
            self._inline_progress_label.setText(label)
            return
        dlg = self._progress_dlg
        if dlg is not None and not dlg.wasCanceled():
            if total > 0:
                dlg.setMaximum(total)
                dlg.setValue(done)
            dlg.setLabelText(label)

    def _on_load_finished(self, entries: List[MapEntry]) -> None:
        # 埋め込み進捗（Maps/Search）がキャンセル済みなら、遅れて届いた完了通知は無視する。
        if self._pending_load_maps_tab and not self._inline_progress_active:
            return
        # PySide6 ではシグナル経由で呼ばれるスロット内で未捕捉の例外が出ると
        # プロセスごと即座に終了（クラッシュ）してしまう。Search 直後に落ちる事象を
        # 防ぐため、ここで例外を捕まえてダイアログ表示に留める。
        try:
            self._on_load_finished_impl(entries)
        except Exception as exc:  # noqa: BLE001
            import traceback
            traceback.print_exc()
            self._close_load_progress_dialog()
            self._btn_load.setEnabled(True)
            QMessageBox.critical(
                self,
                _LOAD_ERROR_TITLE(),
                ui_text("An error occurred while showing the loaded list:\n", "読み込み結果の反映中にエラーが発生しました:\n") + str(exc),
            )

    def _on_load_finished_impl(self, entries: List[MapEntry]) -> None:
        should_auto_mapper_load_new = bool(
            self._pending_load_maps_tab
            and self._steam_id
            and _load_mapper_load_new_after_maps_setting()
        )
        self._update_load_progress_dialog(0, 3, ui_text("Applying loaded data...", "読み込んだデータを反映中..."))
        self._btn_load.setEnabled(True)
        # Snapshot 系ソースでは先に一覧を表示し、サービス列は _start_snapshot_service_refresh が
        # 別スレッドで埋める（下の _apply_filter の後）。
        self._all_entries = entries
        if self._pending_load_maps_tab:
            self._maps_loaded_steam_id = self._steam_id
            self._maps_loaded_source_key = self._pending_load_source_key
        else:
            self._snapshot_loaded_steam_id = self._steam_id
            self._snapshot_loaded_source_key = self._pending_load_source_key
            self._snapshot_loaded_signature = self._pending_load_signature
            self._snapshot_loaded_open = self._pending_load_open
            self._snapshot_columns_pending = bool(entries)
            self._invalidate_bl_preview_link_indices()
        self._sync_active_table_state()
        # スコアキャッシュの読み直しを待っている間に Load を押されると、読み込み完了の処理が入れ子で動き、
        # 新しい一覧を古い一覧で上書きしてしまう。待っている間は Load を押せなくする。
        self._btn_load.setEnabled(False)
        try:
            self._refresh_maps_entries_from_player_caches()
        finally:
            self._btn_load.setEnabled(True)
        self._update_load_progress_dialog(1, 3, ui_text("Preparing table...", "一覧を準備中..."))
        if not entries:
            self._update_count_label()
            self._save_window_state()
            self._close_load_progress_dialog()
            if self._rb_bs.isChecked():
                from_text = self._bs_from_date.date().toString('yyyy/MM/dd')
                to_text = self._bs_to_date.date().toString('yyyy/MM/dd')
                if self._current_bs_date_mode() == "dates":
                    date_summary = ui_text(f"From: {from_text}\nTo: {to_text}\n", f"期間: {from_text} 〜 {to_text}\n")
                else:
                    days = self._bs_days.value()
                    date_summary = ui_text(f"Days: {days}\n", f"直近: {days} 日\n")
                query = self._bs_query_edit.text().strip()
                unranked = self._cb_bs_unranked.isChecked()
                no_ai = self._cb_bs_no_ai.isChecked()
                # 条件の名前は画面の入力欄の表示に合わせる
                QMessageBox.information(
                    self,
                    "BeatSaver",
                    ui_text(
                        "No maps matched the conditions.\n\n"
                        f"Load Query: {query or '(empty)'}\n"
                        f"Max: {self._bs_max_maps.value()}\n",
                        "条件に一致するマップが見つかりませんでした。\n\n"
                        f"検索語: {query or '（空欄）'}\n"
                        f"最大: {self._bs_max_maps.value()}\n",
                    )
                    + date_summary
                    + f"Rating >= {self._bs_min_rating.value()}%\n"
                    + f"Votes >= {self._bs_min_votes.value()}\n"
                    + ui_text(
                        f"Unranked only: {'on' if unranked else 'off'}\n"
                        f"Exclude AI: {'on' if no_ai else 'off'}",
                        f"Unranked のみ: {'オン' if unranked else 'オフ'}\n"
                        f"AI を除外: {'オン' if no_ai else 'オフ'}",
                    )
                )
            self._clear_preview()
            return
        # AccSaber RL のときは ★ フィルタをリセット（★が意味を持たないため）
        is_rl = self._rb_acc_rl.isChecked() or (
            self._rb_open.isChecked() and self._svc_combo.currentData() == "accsaber_rl"
        )
        if is_rl:
            self._star_min.blockSignals(True)
            self._star_max.blockSignals(True)
            self._star_min.setValue(0.0)
            self._star_max.setValue(20.0)
            self._star_min.blockSignals(False)
            self._star_max.blockSignals(False)
        # open + AccSaber RL の場合はヘッダを Service に変更
        if self._rb_open.isChecked() and self._svc_combo.currentData() == "accsaber_rl":
            hdr_item = self._table.horizontalHeaderItem(_COL_ACC_CAT)
            if hdr_item is not None:
                hdr_item.setText("Service")
        # Open モード: プレイリストの曲順で表示するためソートをリセット
        if self._rb_open.isChecked():
            self._table.horizontalHeader().setSortIndicator(-1, Qt.SortOrder.AscendingOrder)
            self._set_current_tab_sort_mode(self._current_sort_mode())
        elif self._rb_bs.isChecked() and not self._current_sort_mode().startswith("reweight_"):
            self._table.horizontalHeader().setSortIndicator(_COL_SOURCE_DATE, Qt.SortOrder.DescendingOrder)
            self._set_current_tab_sort_mode("date_desc")
            self._update_sort_label()
        else:
            self._set_current_tab_sort_mode(self._current_sort_mode())
        self._update_load_progress_dialog(2, 3, ui_text("Rendering rows...", "行を表示中..."))
        self._apply_filter()
        if not self._rb_bs.isChecked():
            self._queue_beatsaver_cache_for_current_entries()
        self._update_load_progress_dialog(3, 3, ui_text("Finalizing view...", "表示を仕上げ中..."))
        if self._pending_load_maps_tab:
            self._save_window_state()
        else:
            self._save_state_after_fill = True
            self._start_snapshot_service_refresh(loaded=True)
        self._close_load_progress_dialog()
        if should_auto_mapper_load_new and self._btn_mapper_top.isEnabled():
            self._start_bl_mapper_stats_task("since", silent=True)

    def _on_load_error(self, msg: str) -> None:
        self._close_load_progress_dialog()
        self._btn_load.setEnabled(True)
        QMessageBox.critical(self, _LOAD_ERROR_TITLE(), msg)

    def _selected_entry(self) -> Optional[MapEntry]:
        selection_model = self._table.selectionModel()
        if selection_model is None:
            return None
        rows = selection_model.selectedRows()
        if not rows:
            return None
        item = self._table.item(rows[0].row(), _COL_SONG)
        if item is None:
            return None
        entry = item.data(Qt.ItemDataRole.UserRole)
        return entry if isinstance(entry, MapEntry) else None

    def _selected_entries(self) -> List[MapEntry]:
        selection_model = self._table.selectionModel()
        if selection_model is None:
            return []
        selected_entries: List[MapEntry] = []
        for model_index in selection_model.selectedRows():
            item = self._table.item(model_index.row(), _COL_SONG)
            if item is None:
                continue
            entry = item.data(Qt.ItemDataRole.UserRole)
            if isinstance(entry, MapEntry):
                selected_entries.append(entry)
        return selected_entries

    def _clear_preview(self) -> None:
        self._preview_selection_token += 1
        self._preview_image.setPixmap(QPixmap())
        set_text(self._preview_image, "(no cover)", "（カバーなし）")
        self._preview_description_text = ""
        self._preview_entry = None
        self._preview_reweights.set_history({})
        self._preview_title_full_text = ui_text("No map selected", "マップが選択されていません")
        self._preview_title_is_placeholder = True
        self._preview_translate_button.setEnabled(False)
        self._preview_bsr_button.setText("")
        self._preview_bsr_button.setProperty("copy_text", "")
        self._preview_bsr_button.setVisible(False)
        self._update_preview_title_label()
        self._show_preview_description()
        self._btn_preview_open.setEnabled(False)
        self._btn_preview_open.setProperty("url", "")
        self._btn_preview_bl.setEnabled(False)
        self._btn_preview_bl.setProperty("url", "")
        self._btn_preview_replay.setEnabled(False)
        self._btn_preview_replay.setProperty("url", "")
        self._btn_preview_download.setEnabled(False)
        self._btn_preview_download.setProperty("url", "")
        self._set_preview_download_outdated(False)
        self._btn_preview_global1_replay.setEnabled(False)
        self._btn_preview_global1_replay.setProperty("url", "")
        self._btn_preview_global1_replay.setProperty("leaderboard_id", "")
        self._btn_preview_global1_replay.setProperty("countries", "")
        self._btn_preview_local1_replay.setEnabled(False)
        self._btn_preview_local1_replay.setProperty("url", "")
        self._btn_preview_local1_replay.setProperty("leaderboard_id", "")
        self._btn_preview_local1_replay.setProperty("countries", "")
        self._btn_preview_ss_replay.setEnabled(False)
        self._btn_preview_ss_replay.setProperty("url", "")
        self._btn_preview_ss1_replay.setEnabled(False)
        self._btn_preview_ss1_replay.setProperty("url", "")
        self._btn_preview_ss1_replay.setProperty("ss_leaderboard_id", "")

    def _resolve_bl_top_replay_url(self, leaderboard_id: str, countries: str = "") -> str:
        cache_key = (leaderboard_id, countries.upper())
        if cache_key in self._bl_top_replay_cache:
            return self._bl_top_replay_cache[cache_key]
        url = _fetch_bl_top_replay_url(self._bl_api_session, leaderboard_id, countries)
        self._bl_top_replay_cache[cache_key] = url
        return url

    def _load_bl_preview_link_indices(self) -> Tuple[Dict[Tuple[str, str, str], str], Dict[Tuple[str, str, str], str]]:
        if self._bl_preview_replay_index is None or self._bl_preview_leaderboard_index is None:
            replay_index: Dict[Tuple[str, str, str], str] = {}
            leaderboard_index: Dict[Tuple[str, str, str], str] = {}
            # Build leaderboard index from ranked maps cache (covers unplayed songs too)
            try:
                for m in score_files.load(_CACHE_DIR / "beatleader_ranked_maps.json", "bl_ranked"):
                    diff = m["difficulty"]
                    map_id = str(m.get("id") or "")
                    song_hash = (m["song"].get("hash") or "").upper()
                    if song_hash and map_id:
                        diff_name = diff.get("difficultyName") or "ExpertPlus"
                        mode_name = diff.get("modeName") or "Standard"
                        leaderboard_index[(song_hash, mode_name, diff_name)] = map_id
            except Exception:
                pass
            steam_id = self._steam_id
            if steam_id:
                try:
                    bl_scores = score_files.load_scores(
                        _CACHE_DIR / f"beatleader_player_scores_{steam_id}.json", "bl_scores")
                    replay_index = score_files.score_index(bl_scores, _build_bl_replay_hash_index)
                    # Player scores override ranked maps (more accurate leaderboard IDs)
                    leaderboard_index.update(score_files.score_index(bl_scores, _build_bl_leaderboard_hash_index))
                except Exception:
                    replay_index = {}
            self._bl_preview_replay_index = replay_index
            self._bl_preview_leaderboard_index = leaderboard_index
        return self._bl_preview_replay_index, self._bl_preview_leaderboard_index

    def _invalidate_bl_preview_link_indices(self) -> None:
        self._bl_preview_replay_index = None
        self._bl_preview_leaderboard_index = None
        self._ss_preview_score_index = None

    def _load_ss_preview_score_index(self) -> Dict[Tuple[str, str, str], Tuple[str, str]]:
        """ScoreSaber の自分スコアから (hash, mode, diff) -> (lb_id, replay付き score_id) を作る。"""
        if self._ss_preview_score_index is None:
            index: Dict[Tuple[str, str, str], Tuple[str, str]] = {}
            steam_id = self._steam_id
            if steam_id:
                ss_scores = score_files.load_scores(_CACHE_DIR / f"scoresaber_player_scores_{steam_id}.json", "ss_scores")
                try:
                    for lb_id_str, item in ss_scores.items():
                        lb = item.get("leaderboard", {}) or {}
                        song_hash = (lb.get("songHash") or "").upper()
                        if not song_hash:
                            continue
                        diff_info = lb.get("difficulty", {}) or {}
                        diff_name = _diff_from_raw(
                            diff_info.get("difficultyRaw") or "",
                            int(diff_info.get("difficulty") or 0),
                        )
                        mode = _mode_from_gamemode(diff_info.get("gameMode") or "SoloStandard")
                        score = item.get("score", {}) or {}
                        score_id = str(score.get("id") or "") if score.get("hasReplay") else ""
                        index[(song_hash, mode, diff_name)] = (str(lb_id_str), score_id)
                except Exception:
                    index = {}
            self._ss_preview_score_index = index
        return self._ss_preview_score_index

    def _refresh_maps_entries_from_player_caches(self) -> None:
        # スコアキャッシュは数十 MB あるので、読み込みは別スレッドで行い、その間も画面を動かす
        _entries, _sid = self._maps_all_entries, self._steam_id
        changed_hashes = self._run_blocking_io(
            lambda: _refresh_entries_from_cached_player_scores(_entries, _sid)
        ) or set()
        if not changed_hashes:
            return
        self._refresh_rows_for_hashes(changed_hashes)
        selected_entry = self._selected_entry()
        if selected_entry is not None and (selected_entry.song_hash or "").upper() in changed_hashes:
            self._update_preview_from_selection()

    def _update_preview_title_label(self) -> None:
        available_width = self._preview_title_widget.width() - self._mtran_toggle.sizeHint().width() - 6
        if self._preview_translate_button.isVisible():
            available_width -= self._preview_translate_button.sizeHint().width() + 6
        if self._preview_bsr_button.isVisible():
            available_width -= self._preview_bsr_button.sizeHint().width() + 6
        available_width = max(available_width, 40)
        elided = self._preview_title_label.fontMetrics().elidedText(
            self._preview_title_full_text,
            Qt.TextElideMode.ElideRight,
            available_width,
        )
        self._preview_title_label.setText(elided)
        self._preview_title_label.setToolTip(self._preview_title_full_text if elided != self._preview_title_full_text else "")

    def _copy_preview_bsr(self) -> None:
        copy_text = str(self._preview_bsr_button.property("copy_text") or "")
        if copy_text:
            QApplication.clipboard().setText(copy_text)

    def _translate_preview_description(self) -> None:
        if self._preview_description_text.strip():
            self._translate_preview_text(self._preview_description_text)

    def _update_preview_from_selection(self) -> None:
        entry = self._selected_entry()
        if entry is None:
            self._clear_preview()
            return
        self._preview_selection_token += 1
        selection_token = self._preview_selection_token

        cached_beatsaver_meta = load_beatsaver_meta_cache().get((entry.song_hash or "").upper())
        _apply_beatsaver_meta(entry, cached_beatsaver_meta)
        if entry.source != "beatsaver":
            self._queue_beatsaver_cache_entries([entry], prioritize=True)
        if not entry.beatleader_page_url or not entry.beatleader_replay_url:
            replay_index, leaderboard_index = self._load_bl_preview_link_indices()
            bl_key = (entry.song_hash.upper(), entry.mode, entry.difficulty)
            leaderboard_id = leaderboard_index.get(bl_key, "")
            replay_url = replay_index.get(bl_key, "")
            if leaderboard_id:
                if not entry.leaderboard_id:
                    entry.leaderboard_id = leaderboard_id
                if not entry.beatleader_page_url:
                    entry.beatleader_page_url = f"https://beatleader.com/leaderboard/global/{leaderboard_id}"
            if replay_url and not entry.beatleader_replay_url:
                entry.beatleader_replay_url = replay_url

        self._preview_entry = entry
        self._update_preview_reweights()
        self._preview_title_full_text = entry.song_name or "(untitled)"
        self._preview_title_is_placeholder = False
        has_bl_stats_source = bool(entry.leaderboard_id and entry.source in ("beatleader", "beatsaver"))
        if entry.beatsaver_key:
            bsr_text = f"BSR: {or_missing(entry.beatsaver_key)}"
            self._preview_bsr_button.setText(bsr_text)
            self._preview_bsr_button.setProperty("copy_text", entry.beatsaver_key or "")
            self._preview_bsr_button.setVisible(True)
        else:
            self._preview_bsr_button.setText("")
            self._preview_bsr_button.setProperty("copy_text", "")
            self._preview_bsr_button.setVisible(False)

        self._preview_description_text = str(entry.beatsaver_description or "").strip()
        self._preview_translate_button.setEnabled(bool(self._preview_description_text))
        self._update_preview_title_label()
        self._show_preview_description()
        self._btn_preview_open.setEnabled(bool(entry.beatsaver_page_url))
        self._btn_preview_open.setProperty("url", entry.beatsaver_page_url)
        song_hash = (entry.song_hash or "").upper()
        song_mode = entry.mode or "Standard"
        song_diff = entry.difficulty or "ExpertPlus"
        self._btn_preview_bl.setEnabled(bool(entry.beatleader_page_url or song_hash))
        self._btn_preview_bl.setProperty("url", entry.beatleader_page_url)
        self._btn_preview_bl.setProperty("song_hash", song_hash)
        self._btn_preview_bl.setProperty("song_mode", song_mode)
        self._btn_preview_bl.setProperty("song_diff", song_diff)
        self._btn_preview_replay.setEnabled(bool(entry.beatleader_replay_url))
        self._btn_preview_replay.setProperty("url", entry.beatleader_replay_url)
        self._btn_preview_download.setEnabled(self._can_download_beatsaver_entry(entry))
        self._set_preview_download_outdated(self._is_beatsaver_entry_outdated(entry))
        self._btn_preview_download.setProperty("url", entry.beatsaver_download_url)

        # ScoreSaber リプレイ（自分 / Global #1）
        ss_index = self._load_ss_preview_score_index()
        ss_lb_id, ss_own_score_id = ss_index.get((song_hash, song_mode, song_diff), ("", ""))
        if not ss_lb_id:
            if entry.ss_leaderboard_id:
                ss_lb_id = str(entry.ss_leaderboard_id)
            elif entry.source == "scoresaber" and entry.leaderboard_id:
                ss_lb_id = str(entry.leaderboard_id)
        ss_own_url = f"https://watch.scoresaber.com/?ssScoreId={ss_own_score_id}" if ss_own_score_id else ""
        self._btn_preview_ss_replay.setEnabled(bool(ss_own_url))
        self._btn_preview_ss_replay.setProperty("url", ss_own_url)
        self._btn_preview_ss1_replay.setEnabled(bool(ss_lb_id or song_hash))
        self._btn_preview_ss1_replay.setProperty("url", "")
        self._btn_preview_ss1_replay.setProperty("ss_leaderboard_id", ss_lb_id)
        self._btn_preview_ss1_replay.setProperty("song_hash", song_hash)
        self._btn_preview_ss1_replay.setProperty("song_mode", song_mode)
        self._btn_preview_ss1_replay.setProperty("song_diff", song_diff)
        bl_leaderboard_id = ""
        if entry.source in ("beatsaver", "beatleader"):
            bl_leaderboard_id = entry.leaderboard_id
        elif entry.beatleader_page_url:
            bl_leaderboard_id = entry.beatleader_page_url.rstrip("/").rsplit("/", 1)[-1]
        if not bl_leaderboard_id:
            replay_index, leaderboard_index = self._load_bl_preview_link_indices()
            bl_leaderboard_id = leaderboard_index.get((song_hash, song_mode, song_diff), "")
            if bl_leaderboard_id and not entry.leaderboard_id:
                entry.leaderboard_id = bl_leaderboard_id
        self._btn_preview_global1_replay.setProperty("leaderboard_id", bl_leaderboard_id)
        self._btn_preview_global1_replay.setProperty("countries", "")
        self._btn_preview_global1_replay.setProperty("song_hash", song_hash)
        self._btn_preview_global1_replay.setProperty("song_mode", song_mode)
        self._btn_preview_global1_replay.setProperty("song_diff", song_diff)
        self._btn_preview_local1_replay.setProperty("leaderboard_id", bl_leaderboard_id)
        self._btn_preview_local1_replay.setProperty("countries", "JP")
        self._btn_preview_local1_replay.setProperty("song_hash", song_hash)
        self._btn_preview_local1_replay.setProperty("song_mode", song_mode)
        self._btn_preview_local1_replay.setProperty("song_diff", song_diff)
        self._btn_preview_global1_replay.setEnabled(bool(entry.beatleader_global1_replay_url))
        self._btn_preview_global1_replay.setProperty("url", entry.beatleader_global1_replay_url)
        self._btn_preview_local1_replay.setEnabled(bool(entry.beatleader_local1_replay_url))
        self._btn_preview_local1_replay.setProperty("url", entry.beatleader_local1_replay_url)
        if song_hash and song_mode and song_diff and (
            bl_leaderboard_id or not (entry.beatleader_global1_replay_url and entry.beatleader_local1_replay_url)
        ):
            def _resolve_replay_links_task() -> None:
                resolved_leaderboard_id = bl_leaderboard_id
                global_url = entry.beatleader_global1_replay_url
                local_url = entry.beatleader_local1_replay_url
                try:
                    if not resolved_leaderboard_id:
                        lb_map = _fetch_bl_leaderboards_by_hash(self._bl_api_session, song_hash)
                        resolved_leaderboard_id = lb_map.get((song_mode, song_diff), "")
                    if resolved_leaderboard_id:
                        if not global_url:
                            global_url = self._resolve_bl_top_replay_url(resolved_leaderboard_id, "")
                        if not local_url:
                            local_url = self._resolve_bl_top_replay_url(resolved_leaderboard_id, "JP")
                except Exception:
                    resolved_leaderboard_id = resolved_leaderboard_id or ""
                    global_url = global_url or ""
                    local_url = local_url or ""
                self._preview_signals.replay_links_resolved.emit(
                    selection_token,
                    resolved_leaderboard_id or "",
                    global_url or "",
                    local_url or "",
                )

            threading.Thread(target=_resolve_replay_links_task, daemon=True).start()

        cover_url = entry.beatsaver_cover_url
        if not cover_url:
            self._preview_image.setPixmap(QPixmap())
            set_text(self._preview_image, "(no cover)", "（カバーなし）")
            return
        self._current_preview_url = cover_url
        cached = self._preview_cache.get(cover_url)
        if cached is None:
            cached = _read_cover_cache(cover_url)
            if cached is not None:
                self._preview_cache[cover_url] = cached
        if cached is not None:
            self._cache_thumbnail_pixmap(cover_url, cached)
            self._set_preview_image(cached)
            return

        self._preview_token += 1
        token = self._preview_token
        self._preview_image.setPixmap(QPixmap())
        set_text(self._preview_image, "Loading cover...", "カバーを読み込み中...")

        def _task() -> None:
            try:
                resp = _get_shared_session().get(cover_url, timeout=10, headers={"Accept": "*/*"})
                resp.raise_for_status()
                self._preview_signals.loaded.emit(token, cover_url, resp.content)
            except Exception as exc:  # noqa: BLE001
                self._preview_signals.error.emit(token, str(exc))

        threading.Thread(target=_task, daemon=True).start()

    def resizeEvent(self, event) -> None:  # type: ignore[override]
        super().resizeEvent(event)
        self._update_preview_title_label()

    def _set_preview_image(self, data: bytes) -> None:
        pixmap = QPixmap()
        if not pixmap.loadFromData(data):
            self._preview_image.setPixmap(QPixmap())
            set_text(self._preview_image, "(failed to decode image)", "（画像を読み込めません）")
            return
        self._preview_image.setPixmap(
            pixmap.scaled(
                160,
                160,
                Qt.AspectRatioMode.KeepAspectRatio,
                Qt.TransformationMode.SmoothTransformation,
            )
        )
        set_text(self._preview_image, "", "")

    def _on_preview_loaded(self, token: int, url: str, data: bytes) -> None:
        if token != self._preview_token or url != self._current_preview_url:
            return
        self._preview_cache[url] = data
        _write_cover_cache(url, data)
        self._cache_thumbnail_pixmap(url, data)
        self._set_preview_image(data)

    def _on_preview_error(self, token: int, msg: str) -> None:
        if token != self._preview_token:
            return
        self._preview_image.setPixmap(QPixmap())
        set_text(self._preview_image, f"(cover load failed)\n{msg}", f"（カバーを取得できません）\n{msg}")

    def _on_preview_replay_links_resolved(
        self,
        selection_token: int,
        leaderboard_id: str,
        global_url: str,
        local_url: str,
    ) -> None:
        if selection_token != self._preview_selection_token:
            return
        entry = self._selected_entry()
        if entry is None:
            return
        if leaderboard_id:
            entry.leaderboard_id = leaderboard_id
        if global_url:
            entry.beatleader_global1_replay_url = global_url
        if local_url:
            entry.beatleader_local1_replay_url = local_url
        self._btn_preview_global1_replay.setProperty("leaderboard_id", leaderboard_id or entry.leaderboard_id)
        self._btn_preview_global1_replay.setProperty("url", global_url)
        self._btn_preview_global1_replay.setEnabled(bool(global_url))
        self._btn_preview_local1_replay.setProperty("leaderboard_id", leaderboard_id or entry.leaderboard_id)
        self._btn_preview_local1_replay.setProperty("url", local_url)
        self._btn_preview_local1_replay.setEnabled(bool(local_url))

    def _cache_thumbnail_pixmap(self, url: str, data: bytes) -> Optional[QPixmap]:
        cached = self._thumbnail_cache.get(url)
        if cached is not None:
            return cached
        pixmap = QPixmap()
        if not pixmap.loadFromData(data):
            return None
        thumb_edge = self._thumbnail_edge_size()
        thumb = pixmap.scaled(
            thumb_edge,
            thumb_edge,
            Qt.AspectRatioMode.KeepAspectRatio,
            Qt.TransformationMode.SmoothTransformation,
        )
        self._thumbnail_cache[url] = thumb
        return thumb

    def _set_cover_cell_thumbnail(self, label: QLabel, url: str) -> None:
        if not url:
            label.clear()
            return
        pixmap = self._thumbnail_cache.get(url)
        if pixmap is not None:
            self._set_cover_label_pixmap(label, pixmap)
            return
        cached_data = self._preview_cache.get(url)
        if cached_data is None:
            cached_data = _read_cover_cache(url)
            if cached_data is not None:
                self._preview_cache[url] = cached_data
        if cached_data is not None:
            pixmap = self._cache_thumbnail_pixmap(url, cached_data)
            if pixmap is not None:
                self._set_cover_label_pixmap(label, pixmap)
                return
        if url == self._thumbnail_active_url or url in self._thumbnail_pending:
            return
        self._thumbnail_pending.add(url)

        if url not in self._thumbnail_queue:
            self._thumbnail_queue.append(url)
        self._pump_thumbnail_queue()

    def _pump_thumbnail_queue(self) -> None:
        if self._thumbnail_active_url:
            return
        while self._thumbnail_queue:
            url = self._thumbnail_queue.pop(0)
            if url not in self._thumbnail_pending:
                continue
            self._thumbnail_active_url = url

            cached_data = _read_cover_cache(url)
            if cached_data is not None:
                self._thumbnail_signals.loaded.emit(url, cached_data)
                return

            def _task() -> None:
                try:
                    # サムネイルは一覧の行数だけ並列に飛ぶため、
                    # CDN への同時接続数を http_client 側で抑える
                    resp = _get_shared_session().get(url, timeout=10, headers={"Accept": "*/*"})
                    resp.raise_for_status()
                    self._thumbnail_signals.loaded.emit(url, resp.content)
                except Exception as exc:  # noqa: BLE001
                    self._thumbnail_signals.error.emit(url, str(exc))

            threading.Thread(target=_task, daemon=True).start()
            return

    def _on_thumbnail_loaded(self, url: str, data: bytes) -> None:
        self._thumbnail_pending.discard(url)
        if self._thumbnail_active_url == url:
            self._thumbnail_active_url = ""
        self._preview_cache[url] = data
        _write_cover_cache(url, data)
        pixmap = self._cache_thumbnail_pixmap(url, data)
        if pixmap is None:
            self._pump_thumbnail_queue()
            return
        for table in (self._snapshot_table, self._maps_table):
            for row in range(table.rowCount()):
                cover_widget = table.cellWidget(row, _COL_COVER)
                if cover_widget is None:
                    continue
                image_label = cover_widget.findChild(QLabel)
                if image_label is not None and str(image_label.property("cover_url") or "") == url:
                    self._set_cover_label_pixmap(image_label, pixmap)
        self._pump_thumbnail_queue()

    def _on_thumbnail_error(self, url: str, _msg: str) -> None:
        self._thumbnail_pending.discard(url)
        if self._thumbnail_active_url == url:
            self._thumbnail_active_url = ""
        self._pump_thumbnail_queue()

    def _on_replay_viewer_changed(self, button, checked: bool) -> None:
        if not checked:
            return
        for mode, radio in self._replay_buttons.items():
            if radio is button and mode != self._replay_viewer_mode:
                self._replay_viewer_mode = mode
                self._save_window_state()
                break

    def _run_blocking_io(self, fn):
        """通信などの時間のかかる処理を別スレッドで動かし、終わるまで画面を動かしながら待つ。

        画面のスレッドで直接通信すると、応答待ちの間（最長 15〜60 秒）画面が固まっていた。
        fn の中では Qt の部品に触らないこと（結果を返して、画面の更新は呼び出し側で行う）。
        """
        result: dict = {}

        def _run() -> None:
            try:
                result["value"] = fn()
            except BaseException as exc:  # noqa: BLE001
                result["exc"] = exc

        worker = threading.Thread(target=_run, daemon=True)
        gc_pause.pause_while(worker.is_alive)
        worker.start()
        # 待ちの深さ。待っている間に別の待ちが入れ子で始まっても、外側が終わるまで「処理中」のままにする
        self._io_depth = getattr(self, "_io_depth", 0) + 1
        QApplication.setOverrideCursor(Qt.CursorShape.WaitCursor)
        try:
            while worker.is_alive():
                QApplication.processEvents()
                worker.join(0.03)
        finally:
            QApplication.restoreOverrideCursor()
            self._io_depth -= 1
        if "exc" in result:
            raise result["exc"]
        return result.get("value")

    def _io_busy(self) -> bool:
        """_run_blocking_io で待っている最中か。"""
        return getattr(self, "_io_depth", 0) > 0

    def _transform_replay_url_for_viewer(self, url: str) -> str:
        """選択中のビューアに合わせて BeatLeader リプレイ URL を変換する。

        BeatLeader: https://replayer.beatleader.com/?scoreId=<id>
        BeatLeader (旧): https://replay.beatleader.com/?scoreId=<id>
        ArcViewer:  https://allpoland.github.io/ArcViewer/?scoreID=<id>
        （scoreId は同一。ArcViewer 側はクエリキーが scoreID）
        """
        if not url:
            return url
        match = re.search(r"[?&]scoreId=(\d+)", url, re.IGNORECASE)
        if not match:
            return url
        score_id = match.group(1)
        if self._replay_viewer_mode == "arc":
            return f"https://allpoland.github.io/ArcViewer/?scoreID={score_id}"
        if self._replay_viewer_mode == "bl_legacy":
            return f"https://replay.beatleader.com/?scoreId={score_id}"
        return f"https://replayer.beatleader.com/?scoreId={score_id}"

    def _open_selected_preview_url(self) -> None:
        if self._io_busy():
            # 前の取得の途中（待っている間に押された）
            return
        self._preview_io_entry = self._selected_entry()
        try:
            self._open_selected_preview_url_impl(self.sender())
        except _PreviewSelectionChanged:
            # 待っている間に別の曲が選ばれた。前の曲の URL を今の曲に付けないよう、何もしない
            return

    def _preview_io(self, fn):
        """プレビュー用の取得。待っている間に選択が変わったら _PreviewSelectionChanged を投げる。"""
        result = self._run_blocking_io(fn)
        if self._selected_entry() is not getattr(self, "_preview_io_entry", None):
            raise _PreviewSelectionChanged()
        return result

    def _open_selected_preview_url_impl(self, sender) -> None:
        url = str(sender.property("url") if sender is not None else self._btn_preview_open.property("url") or "")
        if not url and sender is self._btn_preview_bl:
            h = str(sender.property("song_hash") or "")
            m = str(sender.property("song_mode") or "Standard")
            d = str(sender.property("song_diff") or "ExpertPlus")
            if h:
                lb_map = self._preview_io(lambda: _fetch_bl_leaderboards_by_hash(self._bl_api_session, h))
                lb_id = lb_map.get((m, d), "")
                if lb_id:
                    url = f"https://beatleader.com/leaderboard/global/{lb_id}"
                    sender.setProperty("url", url)
                    entry = self._selected_entry()
                    if entry is not None:
                        entry.beatleader_page_url = url
                        if not entry.leaderboard_id:
                            entry.leaderboard_id = lb_id
        if not url and sender in (self._btn_preview_global1_replay, self._btn_preview_local1_replay):
            leaderboard_id = str(sender.property("leaderboard_id") or "")
            countries = str(sender.property("countries") or "")
            if not leaderboard_id:
                h = str(sender.property("song_hash") or "")
                m = str(sender.property("song_mode") or "Standard")
                d = str(sender.property("song_diff") or "ExpertPlus")
                if h:
                    lb_map = self._preview_io(lambda: _fetch_bl_leaderboards_by_hash(self._bl_api_session, h))
                    leaderboard_id = lb_map.get((m, d), "")
                    if leaderboard_id:
                        sender.setProperty("leaderboard_id", leaderboard_id)
            if leaderboard_id:
                url = self._preview_io(lambda: self._resolve_bl_top_replay_url(leaderboard_id, countries))
                sender.setProperty("url", url)
                entry = self._selected_entry()
                if entry is not None:
                    if sender is self._btn_preview_global1_replay:
                        entry.beatleader_global1_replay_url = url
                    else:
                        entry.beatleader_local1_replay_url = url
        if not url and sender is self._btn_preview_ss1_replay:
            ss_lb_id = str(sender.property("ss_leaderboard_id") or "")
            if not ss_lb_id:
                h = str(sender.property("song_hash") or "")
                m = str(sender.property("song_mode") or "Standard")
                d = str(sender.property("song_diff") or "ExpertPlus")
                if h:
                    ss_lb_id = self._preview_io(lambda: self._resolve_ss_leaderboard_id_by_hash(h, m, d))
                    if ss_lb_id:
                        sender.setProperty("ss_leaderboard_id", ss_lb_id)
            if ss_lb_id:
                url = self._preview_io(lambda: self._resolve_ss_top_replay_url(ss_lb_id))
                sender.setProperty("url", url)
            if not url:
                QMessageBox.information(
                    self,
                    ui_text("ScoreSaber Replay", "ScoreSaber のリプレイ"),
                    ui_text("No ScoreSaber #1 replay was found for this map.", "このマップの ScoreSaber #1 リプレイが見つかりませんでした。"),
                )
        # リプレイ系ボタンは選択中のビューア（BeatLeader / ArcViewer）に合わせて変換する。
        if url and sender in (
            self._btn_preview_replay,
            self._btn_preview_global1_replay,
            self._btn_preview_local1_replay,
        ):
            url = self._transform_replay_url_for_viewer(url)
        if url:
            QDesktopServices.openUrl(QUrl(url))

    def _resolve_ss_leaderboard_id_by_hash(self, song_hash: str, mode: str, difficulty: str) -> str:
        """ScoreSaber API から hash + 難易度で leaderboard id を引く。"""
        diff_num = {"Easy": 1, "Normal": 3, "Hard": 5, "Expert": 7, "ExpertPlus": 9}.get(difficulty, 9)
        game_mode = f"Solo{mode}" if mode else "SoloStandard"
        try:
            resp = self._bl_api_session.get(
                f"https://scoresaber.com/api/leaderboard/by-hash/{song_hash}/info",
                params={"difficulty": diff_num, "gameMode": game_mode},
                timeout=15,
            )
            resp.raise_for_status()
            return str((resp.json() or {}).get("id") or "")
        except Exception:
            return ""

    def _resolve_ss_top_replay_url(self, leaderboard_id: str) -> str:
        """ScoreSaber leaderboard の上位からリプレイ付き最上位スコアの視聴 URL を得る。"""
        if leaderboard_id in self._ss_top_replay_cache:
            return self._ss_top_replay_cache[leaderboard_id]
        url = ""
        try:
            resp = self._bl_api_session.get(
                f"https://scoresaber.com/api/leaderboard/by-id/{leaderboard_id}/scores",
                params={"page": 1},
                timeout=15,
            )
            resp.raise_for_status()
            for score in (resp.json() or {}).get("scores") or []:
                if score.get("hasReplay") and score.get("id"):
                    url = f"https://watch.scoresaber.com/?ssScoreId={score['id']}"
                    break
        except Exception:
            url = ""
        self._ss_top_replay_cache[leaderboard_id] = url
        return url

    def _resolve_beatsaver_download_url(self, entry: MapEntry) -> str:
        url = str(entry.beatsaver_download_url or "").strip()
        if url.startswith(("http://", "https://")):
            return url
        if url.startswith("beatsaver://"):
            key = url.split("://", 1)[1].strip()
            if key:
                return f"https://beatsaver.com/api/download/key/{key}"
        key = str(entry.beatsaver_key or "").strip()
        if key:
            return f"https://beatsaver.com/api/download/key/{key}"
        return ""

    def _build_beatsaver_folder_name(self, entry: MapEntry) -> str:
        key = str(entry.beatsaver_key or "").strip() or "custom"
        title = re.sub(r'[\\/:*?"<>|]', '', (entry.song_name or '').strip())
        title = re.sub(r'\s+', ' ', title).strip(' .') or 'Unknown Song'
        return f"{key} ({title})"

    def _find_beatsaver_map_root(self, extracted_dir: Path) -> Optional[Path]:
        for info_name in ("Info.dat", "info.dat"):
            for info_path in extracted_dir.rglob(info_name):
                if info_path.is_file():
                    return info_path.parent
        return None

    def _should_refilter_for_install_state_change(self) -> bool:
        return self._rb_bs.isChecked() and (
            not self._cb_bs_not_downloaded.isChecked()
            or not self._cb_bs_downloaded.isChecked()
        )

    def _refresh_beatsaver_entry_install_state(self, target_entry: MapEntry) -> None:
        if self._should_refilter_for_install_state_change() or not (target_entry.song_hash or "").strip():
            self._apply_filter()
            self._restore_selected_entry(target_entry)
            self._update_preview_from_selection()
            return

        self._refresh_rows_for_hashes({target_entry.song_hash.upper()})
        self._update_selection_status()
        self._restore_selected_entry(target_entry)
        self._update_preview_from_selection()

    def _refresh_downloaded_state_after_install(self, target_entry: MapEntry, installed_dir: Optional[Path] = None) -> None:
        custom_levels_dir = self._custom_levels_dir()
        self._installed_beatsaber_dir = str(custom_levels_dir) if custom_levels_dir else ""
        beatsaver_key = str(target_entry.beatsaver_key or "").strip().lower()
        if beatsaver_key:
            self._installed_level_keys.add(beatsaver_key)
            if installed_dir is not None:
                self._installed_level_dirs[beatsaver_key] = installed_dir
                dirs = self._installed_level_all_dirs.setdefault(beatsaver_key, [])
                if installed_dir not in dirs:
                    dirs.append(installed_dir)
        self._refresh_beatsaver_entry_install_state(target_entry)

    def _can_download_beatsaver_entry(self, entry: MapEntry, compute: bool = False) -> bool:
        return (
            entry.source == "beatsaver"
            and bool(self._resolve_beatsaver_download_url(entry))
            and (
                not self._is_beatsaver_entry_installed(entry)
                or self._is_beatsaver_entry_outdated(entry, compute=compute)
            )
        )

    def _installed_beatsaver_map_dir(self, entry: MapEntry) -> Optional[Path]:
        beatsaver_key = str(entry.beatsaver_key or "").strip().lower()
        if not beatsaver_key:
            return None
        self._refresh_installed_levels_cache()
        if not self._installed_beatsaber_dir:
            return None
        return self._installed_level_dirs.get(beatsaver_key)

    def _can_delete_beatsaver_entry(self, entry: MapEntry) -> bool:
        return entry.source == "beatsaver" and self._installed_beatsaver_map_dir(entry) is not None

    def _download_beatsaver_entry(self, entry: MapEntry, show_dialogs: bool = True) -> bool:
        custom_levels_dir = self._custom_levels_dir()
        if not custom_levels_dir:
            if show_dialogs:
                QMessageBox.warning(self, "OneClickDownload", ui_text("The Beat Saber folder is not set. Set it in Settings.", "Beat Saber フォルダが設定されていません。「設定」で設定してください。"))
            return False

        if self._io_busy():
            return False
        download_url = self._run_blocking_io(lambda: self._resolve_beatsaver_download_url(entry))
        if not download_url:
            if show_dialogs:
                QMessageBox.warning(self, "OneClickDownload", ui_text("Could not get the download URL.", "ダウンロード URL を取得できませんでした。"))
            return False

        # 更新ありなら、入っている古い版のフォルダを新しい版で置き換える
        old_dirs: List[Path] = []
        if self._is_beatsaver_entry_installed(entry):
            if not self._is_beatsaver_entry_outdated(entry, compute=True):
                self._refresh_downloaded_state_after_install(entry)
                if show_dialogs:
                    QMessageBox.information(self, "OneClickDownload", ui_text("This map is already in Beat Saber.", "このマップはすでに Beat Saber にインストールされています。"))
                return True
            beatsaver_key = str(entry.beatsaver_key or "").strip().lower()
            old_dirs = list(self._installed_level_all_dirs.get(beatsaver_key) or [])
            single = self._installed_level_dirs.get(beatsaver_key)
            if single is not None and single not in old_dirs:
                old_dirs.append(single)
        old_hashes = {str(d): self._installed_hash_cache.hash_of(d, compute=True) for d in old_dirs}
        beatsaver_key = str(entry.beatsaver_key or "").strip().lower()
        leftovers: List[str] = []

        target_dir = custom_levels_dir / self._build_beatsaver_folder_name(entry)

        def _download_and_install() -> None:
            # 別スレッドで動く（Qt の部品には触らない）
            # 上書きで消すのは、BeatSaver でこの key の古い版だと確かめられたフォルダだけ。
            # フォルダ名の先頭が key に見えるだけの別の譜面を消さないため。
            for old_dir in old_dirs:
                if not installed_maps.old_version_belongs_to_key(
                    _get_shared_session(), old_hashes.get(str(old_dir)) or "", beatsaver_key, BEATSAVER_API_BASE
                ):
                    raise RuntimeError(ui_text(
                        f"Did not overwrite: could not confirm that the folder \"{old_dir.name}\" is an older version of this map on BeatSaver.",
                        f"上書きしませんでした。フォルダ「{old_dir.name}」がこのマップの古いバージョンであることを BeatSaver で確認できませんでした。",
                    ))
            custom_levels_dir.mkdir(parents=True, exist_ok=True)
            response = _get_shared_session().get(download_url, timeout=60, headers={"Accept": "*/*"})
            response.raise_for_status()

            with tempfile.TemporaryDirectory(prefix="mbss_bsdl_") as tmp_dir_str:
                tmp_dir = Path(tmp_dir_str)
                archive_path = tmp_dir / "map.zip"
                archive_path.write_bytes(response.content)

                extract_dir = tmp_dir / "extract"
                extract_dir.mkdir(parents=True, exist_ok=True)
                with zipfile.ZipFile(archive_path) as zip_file:
                    zip_file.extractall(extract_dir)

                map_root = self._find_beatsaver_map_root(extract_dir)
                if map_root is None:
                    raise RuntimeError(ui_text("Info.dat was not found in the map zip.", "マップの zip の中に Info.dat が見つかりませんでした。"))
                replacing = {str(d).lower() for d in old_dirs}
                if target_dir.exists() and str(target_dir).lower() not in replacing:
                    raise RuntimeError(ui_text(f"The destination folder already exists: {target_dir.name}", f"保存先フォルダがすでに存在します: {target_dir.name}"))
                if not old_dirs:
                    shutil.copytree(map_root, target_dir)
                    return
                # 上書き：新しい版を CustomLevels の中の作業用フォルダへ写し、古い版を退避用の名前に
                # 変えてから（名前の変更は途中で半端に消えない）、作業用フォルダを正式な名前にする。
                # 古い版が使用中で名前を変えられなければ、元に戻して古い版をそのまま残す。
                # 作業用・退避用の名前は英数字で始めないので、途中で残っても譜面とは数えない。
                staging_dir = custom_levels_dir / f"~mbss_update_{target_dir.name}"
                if staging_dir.exists():
                    shutil.rmtree(staging_dir)
                shutil.copytree(map_root, staging_dir)
                moved: List[Tuple[Path, Path]] = []
                try:
                    for index, old_dir in enumerate(old_dirs):
                        if not old_dir.exists():
                            continue
                        backup_dir = custom_levels_dir / f"~mbss_old_{index}_{old_dir.name}"
                        if backup_dir.exists():
                            shutil.rmtree(backup_dir)
                        old_dir.rename(backup_dir)
                        moved.append((old_dir, backup_dir))
                    staging_dir.rename(target_dir)
                except Exception:
                    for old_dir, backup_dir in reversed(moved):
                        try:
                            backup_dir.rename(old_dir)
                        except Exception:
                            pass
                    shutil.rmtree(staging_dir, ignore_errors=True)
                    raise
                for _old_dir, backup_dir in moved:
                    shutil.rmtree(backup_dir, ignore_errors=True)
                    if backup_dir.exists():
                        leftovers.append(backup_dir.name)

        try:
            self._run_blocking_io(_download_and_install)
        except Exception as exc:
            if show_dialogs:
                QMessageBox.critical(self, "OneClickDownload", ui_text("Failed to download the map.\n\n", "マップのダウンロードに失敗しました。\n\n") + str(exc))
            return False

        if old_dirs:
            self._installed_level_all_dirs[beatsaver_key] = [target_dir]
            self._installed_hash_cache.remember(target_dir, installed_maps.compute_level_hash(target_dir))
            self._installed_hash_cache.save()
        self._refresh_downloaded_state_after_install(entry, installed_dir=target_dir)
        if leftovers and show_dialogs:
            QMessageBox.warning(
                self,
                "OneClickDownload",
                ui_text(
                    "The map was updated, but the old version's folder could not be removed. Delete it from CustomLevels:\n\n",
                    "マップは更新しましたが、古いバージョンのフォルダを削除できませんでした。CustomLevels から削除してください。\n\n",
                ) + "\n".join(leftovers),
            )
        return True

    def _delete_beatsaver_entry(self, entry: MapEntry, show_dialogs: bool = False) -> bool:
        if self._io_busy():
            # ダウンロード・上書きの途中。同じフォルダを同時に触らないよう、何もしない
            return False
        target_dir = self._installed_beatsaver_map_dir(entry)
        if target_dir is None:
            self._refresh_installed_levels_cache(force=True)
            self._refresh_beatsaver_entry_install_state(entry)
            return False

        try:
            shutil.rmtree(target_dir)
        except Exception as exc:
            if show_dialogs:
                QMessageBox.critical(self, _DELETE_MAP_TITLE(), ui_text("Failed to delete the map.\n\n", "マップの削除に失敗しました。\n\n") + str(exc))
            return False

        beatsaver_key = str(entry.beatsaver_key or "").strip().lower()
        if beatsaver_key:
            self._installed_level_keys.discard(beatsaver_key)
            self._installed_level_dirs.pop(beatsaver_key, None)
            self._installed_level_all_dirs.pop(beatsaver_key, None)
        self._refresh_beatsaver_entry_install_state(entry)
        return True

    def _download_selected_preview_entry(self) -> None:
        if self._io_busy():
            # 前のダウンロードの途中
            return
        entry = self._selected_entry()
        if entry is None:
            QMessageBox.information(self, "OneClickDownload", ui_text("No map is selected.", "マップが選択されていません。"))
            return
        self._download_beatsaver_entry(entry)

    def _download_selected_entries(self, show_dialogs: bool = True) -> None:
        if self._io_busy():
            # 前のダウンロードの途中。押しても「失敗」と数えないよう、何もしない
            return
        entries = [
            entry for entry in self._selected_entries()
            if self._can_download_beatsaver_entry(entry, compute=True)
        ]
        if not entries:
            if show_dialogs:
                QMessageBox.information(self, _DOWNLOAD_TITLE(), ui_text("No downloadable maps are selected.", "ダウンロード可能なマップが選択されていません。"))
            return

        success_count = 0
        failed_count = 0
        for entry in entries:
            if self._download_beatsaver_entry(entry, show_dialogs=False):
                success_count += 1
            else:
                failed_count += 1

        if not show_dialogs:
            return
        if failed_count:
            QMessageBox.warning(
                self,
                _DOWNLOAD_TITLE(),
                ui_text(f"{success_count} maps downloaded, {failed_count} failed.",
                        f"{success_count} 件のマップをダウンロードしました。{failed_count} 件は失敗しました。"),
            )
        else:
            QMessageBox.information(
                self,
                _DOWNLOAD_TITLE(),
                ui_text(f"{success_count} maps downloaded.", f"{success_count} 件のマップをダウンロードしました。"),
            )

    def _maps_table_selected_entries(self) -> List[MapEntry]:
        """Maps 一覧テーブルで選択中の MapEntry を返す。"""
        table = self._maps_table
        selection_model = table.selectionModel()
        if selection_model is None:
            return []
        entries: List[MapEntry] = []
        for model_index in selection_model.selectedRows():
            item = table.item(model_index.row(), _COL_SONG)
            if item is None:
                continue
            entry = item.data(Qt.ItemDataRole.UserRole)
            if isinstance(entry, MapEntry):
                entries.append(entry)
        return entries

    def _delete_selected_entries(self, show_dialogs: bool = False) -> None:
        """Maps 一覧で選択中のダウンロード済み譜面を Beat Saber から削除する。"""
        if self._io_busy():
            return
        self._refresh_installed_levels_cache(force=True)
        entries = [
            entry for entry in self._maps_table_selected_entries()
            if self._can_delete_beatsaver_entry(entry)
        ]
        if not entries:
            if show_dialogs:
                QMessageBox.information(self, _DELETE_MAP_TITLE(), ui_text("No deletable maps are selected.", "削除できるマップが選択されていません。"))
            return

        deleted = 0
        failed = 0
        for entry in entries:
            if self._delete_beatsaver_entry(entry, show_dialogs=False):
                deleted += 1
            else:
                failed += 1

        if not show_dialogs:
            return
        if failed:
            QMessageBox.warning(self, _DELETE_MAP_TITLE(), ui_text(f"{deleted} maps deleted, {failed} failed.", f"{deleted} 件のマップを削除しました。{failed} 件は失敗しました。"))
        else:
            QMessageBox.information(self, _DELETE_MAP_TITLE(), ui_text(f"{deleted} maps deleted.", f"{deleted} 件のマップを削除しました。"))

    def _setWindowTitle_source(self, src: str) -> None:
        title = f"{PLAYLIST_WINDOW_TITLE[0]} - {src}", f"{PLAYLIST_WINDOW_TITLE[1]} - {src}"
        if self.windowTitle() != ui_text(*title):
            set_window_title(self, *title)

    def _open_batch_export(self) -> None:
        pass  # 互換性のため残す（右パネルは常時表示）

    def _load_export_dir(self) -> str:
        """前回のエクスポート先フォルダを読み込む。"""
        return load_playlist_export_dir()

    def _save_export_dir(self, folder: str) -> None:
        """エクスポート先フォルダを保存する。"""
        self._export_dir = folder
        save_playlist_export_dir(folder)

    def _batch_load_configs(self) -> "List[_BatchConfig]":
        """保存済みバッチ設定を読み込む。"""
        return load_playlist_batch_configs()

    def _batch_save_configs(self) -> None:
        """バッチ設定をファイルに保存する。"""
        try:
            _save_playlist_batch_configs(self._batch_configs)
        except Exception:
            pass

    def _batch_set_all_enabled(self, enabled: bool) -> None:
        """\u3059\u3079\u3066\u306e\u30d0\u30c3\u30c1\u8a2d\u5b9a\u306e enabled \u3092\u4e00\u62ec\u5909\u66f4\u3057\u3066\u4fdd\u5b58\u3059\u308b\u3002"""
        for cfg in self._batch_configs:
            cfg.enabled = enabled
        self._batch_save_configs()
        self._batch_refresh_queue()

    def _batch_refresh_queue(self) -> None:
        """バッチキューの表示を更新する。"""
        self._batch_queue_list.blockSignals(True)
        self._batch_queue_list.clear()
        enabled_count = 0
        for cfg in self._batch_configs:
            item = QListWidgetItem(cfg.display_text())
            item.setFlags(item.flags() | Qt.ItemFlag.ItemIsUserCheckable)
            item.setCheckState(Qt.CheckState.Checked if cfg.enabled else Qt.CheckState.Unchecked)
            self._batch_queue_list.addItem(item)
            if cfg.enabled:
                enabled_count += 1
        set_text(self._batch_count_label, f"{enabled_count} item{'s' if enabled_count != 1 else ''}", f"{enabled_count} 件")
        self._batch_queue_list.blockSignals(False)
        self._update_batch_queue_actions()

    def _update_batch_queue_actions(self) -> None:
        selected_count = len(self._batch_queue_list.selectedItems())
        self._btn_bq_load.setEnabled(selected_count == 1)
        self._btn_bq_remove.setEnabled(selected_count >= 1)

    def _batch_restore_selected(self) -> None:
        rows = sorted({self._batch_queue_list.row(item) for item in self._batch_queue_list.selectedItems()})
        if len(rows) != 1:
            return
        row = rows[0]
        if not (0 <= row < len(self._batch_configs)):
            return
        cfg = self._batch_configs[row]

        radio_map = {
            "ss": self._rb_ss,
            "bl": self._rb_bl,
            "acc": self._rb_acc_rl,
            "rl": self._rb_acc_rl,
            "bs": self._rb_bs,
        }
        source_button = radio_map.get(cfg.source)
        if source_button is None:
            QMessageBox.information(self, ui_text("Batch Load", "Batch の読み込み"), ui_text("Unsupported source: ", "対応していない読み込み元: ") + str(cfg.source))
            return

        period = cfg.reweight_period if cfg.sorts_by_reweight else ""
        if cfg.sorts_by_reweight:
            self._reload_reweights()
            if not period or self._reweight_combo.findData(period) < 0:
                QMessageBox.warning(self, ui_text("Batch Load", "Batch の読み込み"),
                                    ui_text("Reweight data unavailable: ", "リウェイトの記録がありません: ") + period)
                return
        self.select_source_tab("maps" if cfg.source == "bs" else "snapshot")
        self._reset_filters()
        source_button.setChecked(True)
        self._set_highest_diff_only_for_tab(cfg.highest_diff_only)
        self._apply_highest_diff_only_for_current_tab()
        self._reweight_combo.setCurrentIndex(self._reweight_combo.findData(period))

        widgets = [
            self._search_edit,
            self._memo_search_edit,
            self._star_min,
            self._star_max,
            self._cb_sts_cleared,
            self._cb_sts_nf,
            self._cb_sts_unplayed,
            self._cb_sts_queued,
            self._cb_cat_true,
            self._cb_cat_standard,
            self._cb_cat_tech,
            self._bs_query_edit,
            self._bs_window_label,
            self._bs_from_label,
            self._bs_max_maps,
            self._bs_days,
            self._bs_from_date,
            self._bs_to_date,
            self._bs_min_rating,
            self._bs_filter_min_rating,
            self._bs_min_votes,
            self._bs_filter_min_votes,
            self._mapper_played_filter_slider,
            self._mapper_played_filter_value,
            self._cb_bs_unranked,
            self._cb_bs_no_ai,
            self._rb_exp_single,
            self._rb_exp_split,
        ]
        for widget in widgets:
            widget.blockSignals(True)
        try:
            self._search_edit.setText(cfg.song_filter)
            self._memo_search_edit.clear()
            self._star_min.setValue(cfg.star_min)
            self._star_max.setValue(cfg.star_max)
            self._cb_sts_cleared.setChecked(cfg.show_cleared)
            self._cb_sts_nf.setChecked(cfg.show_nf)
            self._cb_sts_unplayed.setChecked(cfg.show_unplayed)
            self._cb_sts_queued.setChecked(cfg.show_queued)
            self._cb_cat_true.setChecked(cfg.cat_true)
            self._cb_cat_standard.setChecked(cfg.cat_standard)
            self._cb_cat_tech.setChecked(cfg.cat_tech)
            self._bs_query_edit.setText(cfg.bs_query)
            self._bs_window_label.setChecked(cfg.bs_date_mode != "dates")
            self._bs_from_label.setChecked(cfg.bs_date_mode == "dates")
            self._bs_max_maps.setValue(cfg.bs_max_maps)
            self._bs_days.setValue(cfg.bs_days)
            if cfg.bs_to_date:
                self._bs_to_date.setDate(QDate.fromString(cfg.bs_to_date, "yyyy-MM-dd"))
            if cfg.bs_from_date:
                self._bs_from_date.setDate(QDate.fromString(cfg.bs_from_date, "yyyy-MM-dd"))
            self._apply_bs_date_mode_ui()
            self._set_bs_rating_value(cfg.bs_min_rating)
            self._set_bs_votes_value(cfg.bs_min_votes)
            self._mapper_played_filter_slider.setValue(cfg.mapper_played_min)
            self._mapper_played_filter_value.setValue(cfg.mapper_played_min)
            self._cb_bs_unranked.setChecked(cfg.bs_unranked_only)
            self._cb_bs_no_ai.setChecked(cfg.bs_exclude_ai)
            self._rb_exp_single.setChecked(cfg.split_mode == "single")
            self._rb_exp_split.setChecked(cfg.split_mode in ("star", "category", "week"))
            self._rb_exp_split_alt.setChecked(cfg.split_mode == "month")
            sort_col, sort_order = _sort_indicator_from_mode(cfg.sort_mode, _SOURCE_SCORE_SERVICES.get(cfg.source, ""))
            self._set_current_tab_sort_mode(cfg.sort_mode)
            self._table.horizontalHeader().setSortIndicator(sort_col, sort_order)
        finally:
            for widget in widgets:
                widget.blockSignals(False)

        self._update_sort_label()
        self._load_data(reset_filters=False)

    def _on_batch_item_changed(self, item: QListWidgetItem) -> None:
        """チェックボックスの変化を _BatchConfig.enabled に反映して保存する。"""
        row = self._batch_queue_list.row(item)
        if 0 <= row < len(self._batch_configs):
            self._batch_configs[row].enabled = (item.checkState() == Qt.CheckState.Checked)
            self._batch_save_configs()
            enabled_count = sum(1 for cfg in self._batch_configs if cfg.enabled)
            set_text(self._batch_count_label, f"{enabled_count} item{'s' if enabled_count != 1 else ''}", f"{enabled_count} 件")

    def _batch_remove_selected(self) -> None:
        rows = sorted(
            {self._batch_queue_list.row(s) for s in self._batch_queue_list.selectedItems()},
            reverse=True,
        )
        for r in rows:
            del self._batch_configs[r]
        self._batch_save_configs()
        self._batch_refresh_queue()

    def _batch_clear(self) -> None:
        if not self._batch_configs:
            return
        ans = QMessageBox.question(
            self, ui_text("Clear Queue", "キューのクリア"),
            ui_text(f"Clear all {len(self._batch_configs)} items from the queue?",
                    f"キューの {len(self._batch_configs)} 件をすべて削除しますか？"),
            QMessageBox.StandardButton.Yes | QMessageBox.StandardButton.No,
            QMessageBox.StandardButton.No,
        )
        if ans != QMessageBox.StandardButton.Yes:
            return
        self._batch_configs.clear()
        self._batch_save_configs()
        self._batch_refresh_queue()

    def _add_to_batch(self) -> None:
        """現在のフィルタ条件をバッチキューに追加する。"""
        if not self._all_entries:
            QMessageBox.information(self, _ADD_TO_BATCH_TITLE(), ui_text("No data loaded.", "読み込んだデータがありません。"))
            return

        search_text = self._search_edit.text().strip()

        is_acc_any = self._rb_acc_rl.isChecked()

        if self._rb_ss.isChecked():
            src_tag = "ss"
        elif self._rb_bl.isChecked():
            src_tag = "bl"
        elif self._rb_bs.isChecked():
            src_tag = "bs"
        elif self._rb_open.isChecked():
            # 開いたプレイリスト（.bplist）のパスを Batch に保存する仕組みが無い。
            # 追加すると、空の bplist やランク譜面一覧全体を書き出してしまうので、追加させない。
            QMessageBox.information(
                self,
                _ADD_TO_BATCH_TITLE(),
                ui_text(
                    "Playlists opened in Open mode can't be added to Batch.\n"
                    "Use Export to save this playlist directly.",
                    "「プレイリストを開く」で開いたプレイリストは Batch に追加できません。\n"
                    "「出力」でこのプレイリストを直接保存してください。",
                ),
            )
            return
        else:
            src_tag = "rl"
        src_label = _BATCH_SRC_PREFIX.get(src_tag, src_tag.upper())
        split_mode = self._current_export_split_mode()
        display_style = {
            "category": "cat",
            "star": "split",
            "week": "week",
            "month": "month",
        }.get(split_mode, "")
        filename_base = ""
        name = "_".join(p for p in [src_label, display_style] if p)
        sort_mode = self._current_sort_mode()
        # メモ・DL・Del の並びは Batch に保存できない
        screen_only_sort = sort_mode.startswith(("memo_", "dl_", "del_"))
        if screen_only_sort or self._memo_search_edit.text().strip():
            ans = QMessageBox.question(
                self, _ADD_TO_BATCH_TITLE(),
                ui_text(
                    "The memo filter and the Memo, DL and Del sort orders are not included in Batch.\n"
                    "Add the other conditions without them?",
                    "メモの絞り込みと、Memo・DL・Del の並び順は Batch に含まれません。\n"
                    "それ以外の条件だけで追加しますか？",
                ),
                QMessageBox.StandardButton.Yes | QMessageBox.StandardButton.No,
                QMessageBox.StandardButton.No,
            )
            if ans != QMessageBox.StandardButton.Yes:
                return
        if screen_only_sort:
            sort_mode = "date_desc" if self._is_maps_tab() else "status_desc"

        cfg = _BatchConfig(
            label=name,
            filename_base=filename_base,
            source=src_tag,
            show_cleared=self._cb_sts_cleared.isChecked(),
            show_nf=self._cb_sts_nf.isChecked(),
            show_unplayed=self._cb_sts_unplayed.isChecked(),
            show_queued=self._cb_sts_queued.isChecked(),
            cat_true=self._cb_cat_true.isChecked() if is_acc_any else True,
            cat_standard=self._cb_cat_standard.isChecked() if is_acc_any else True,
            cat_tech=self._cb_cat_tech.isChecked() if is_acc_any else True,
            star_min=self._star_min.value(),
            star_max=self._star_max.value(),
            highest_diff_only=self._cb_top_diff_only.isChecked(),
            split_mode=split_mode,
            sort_mode=sort_mode,
            reweight_period=self._reweight_period() if sort_mode.startswith("reweight_") else "",
            song_filter=search_text,
            bs_query=self._bs_query_edit.text().strip() if src_tag == "bs" else "",
            bs_date_mode=self._current_bs_date_mode() if src_tag == "bs" else "days",
            bs_from_date=self._bs_from_date.date().toString("yyyy-MM-dd") if src_tag == "bs" else "",
            bs_to_date=self._bs_to_date.date().toString("yyyy-MM-dd") if src_tag == "bs" else "",
            bs_days=self._bs_days.value() if src_tag == "bs" else 7,
            bs_max_maps=self._bs_max_maps.value() if src_tag == "bs" else 1000,
            bs_min_rating=self._bs_min_rating.value() if src_tag == "bs" else 50,
            bs_min_votes=self._bs_min_votes.value() if src_tag == "bs" else 0,
            mapper_played_min=self._mapper_played_filter_slider.value() if self._is_maps_tab() else 0,
            bs_unranked_only=self._cb_bs_unranked.isChecked() if src_tag == "bs" else True,
            bs_exclude_ai=self._cb_bs_no_ai.isChecked() if src_tag == "bs" else True,
        )
        self._batch_configs.append(cfg)
        self._batch_save_configs()
        self._batch_refresh_queue()

    def _current_export_split_mode(self) -> str:
        if self._rb_exp_single.isChecked():
            return "single"
        if self._rb_exp_split_alt.isVisible() and self._rb_exp_split_alt.isChecked():
            return "month"
        if self._rb_acc_rl.isChecked() or (
            self._rb_open.isChecked() and self._svc_combo.currentData() == "accsaber_rl"
        ):
            return "category"
        if self._is_maps_tab():
            return "week"
        return "star"

    def _batch_add_presets(self) -> None:
        """チェックされたプリセットをバッチキューに追加する（即時・データロード不要）。同一設定は追加しない。"""
        checked: List[_BatchPreset] = []
        for i in range(self._preset_list_w.count()):
            it = self._preset_list_w.item(i)
            if it.checkState() == Qt.CheckState.Checked:
                checked.append(it.data(Qt.ItemDataRole.UserRole))
        if not checked:
            QMessageBox.information(self, _ADD_TO_BATCH_TITLE(), _NO_PRESETS_TEXT())
            return

        added = 0
        for p in checked:
            src_pfx = _BATCH_SRC_PREFIX.get(p.source, p.source.upper())
            if p.source in ("rl", "acc"):
                if p.split_by_star and not p.rl_cat:
                    split_mode = "category"
                    cat_true = cat_standard = cat_tech = True
                else:
                    split_mode = "single"
                    cat_true = p.rl_cat == "true"
                    cat_standard = p.rl_cat == "standard"
                    cat_tech = p.rl_cat == "tech"
            else:
                cat_true = cat_standard = cat_tech = True
                split_mode = "star" if p.split_by_star else "single"
            split_code = {"star": "split", "category": "cat", "single": "single"}.get(split_mode, split_mode)
            batch_label = f"{src_pfx}_{split_code}"

            cfg = _BatchConfig(
                label=batch_label,
                filename_base=p.filename_base,
                source=p.source,
                show_cleared=not p.uncleared,
                show_nf=True,
                show_unplayed=True,
                show_queued=False,
                cat_true=cat_true,
                cat_standard=cat_standard,
                cat_tech=cat_tech,
                split_mode=split_mode,
                sort_mode=p.sort_mode,
            )
            # 同一設定が已存在する場合はスキップ
            def _is_duplicate(existing: _BatchConfig, new: _BatchConfig) -> bool:
                return (
                    existing.source == new.source and
                    existing.split_mode == new.split_mode and
                    existing.sort_mode == new.sort_mode and
                    existing.show_cleared == new.show_cleared and
                    existing.show_nf == new.show_nf and
                    existing.show_unplayed == new.show_unplayed and
                    existing.show_queued == new.show_queued and
                    existing.cat_true == new.cat_true and
                    existing.cat_standard == new.cat_standard and
                    existing.cat_tech == new.cat_tech and
                    existing.bs_query == new.bs_query and
                    existing.bs_date_mode == new.bs_date_mode and
                    existing.bs_from_date == new.bs_from_date and
                    existing.bs_to_date == new.bs_to_date and
                    existing.bs_days == new.bs_days and
                    existing.bs_max_maps == new.bs_max_maps and
                    existing.bs_min_rating == new.bs_min_rating and
                    existing.bs_min_votes == new.bs_min_votes and
                    existing.mapper_played_min == new.mapper_played_min and
                    existing.bs_unranked_only == new.bs_unranked_only and
                    existing.bs_exclude_ai == new.bs_exclude_ai
                )
            if any(_is_duplicate(e, cfg) for e in self._batch_configs):
                continue
            self._batch_configs.append(cfg)
            added += 1

        if added == 0:
            QMessageBox.information(self, _ADD_TO_BATCH_TITLE(), ui_text("All selected presets are already in the queue.", "選択したプリセットは、すべてキューに追加済みです。"))
            return
        self._batch_save_configs()
        self._batch_refresh_queue()

    def _on_export_progress(self, done: int, total: int, label: str) -> None:
        if self._batch_progress_dlg and not self._batch_progress_dlg.wasCanceled():
            if total > 0:
                self._batch_progress_dlg.setMaximum(total)
                self._batch_progress_dlg.setValue(done)
            self._batch_progress_dlg.setLabelText(label)

    def _on_export_finished(self, result: list) -> None:
        if self._batch_progress_dlg:
            self._batch_progress_dlg.close()
            self._batch_progress_dlg = None
        self._btn_batch_export_all.setEnabled(True)
        self._btn_quick_export.setEnabled(True)
        saved: List[str] = result[0]
        errors: List[str] = result[1]
        self._show_bplist_covers_dialog(
            f"Export Complete — {len(saved)} file(s)",
            self._export_dir,
            saved,
            errors,
        )

    def _on_export_error(self, msg: str) -> None:
        if self._batch_progress_dlg:
            self._batch_progress_dlg.close()
            self._batch_progress_dlg = None
        self._btn_batch_export_all.setEnabled(True)
        self._btn_quick_export.setEnabled(True)
        QMessageBox.critical(self, ui_text("Export Error", "出力エラー"), msg)

    def _quick_export_presets(self) -> None:
        """チェックされたプリセットをキューに追加せず直接エクスポートする。"""
        checked: List[_BatchPreset] = []
        for i in range(self._preset_list_w.count()):
            it = self._preset_list_w.item(i)
            if it.checkState() == Qt.CheckState.Checked:
                checked.append(it.data(Qt.ItemDataRole.UserRole))
        if not checked:
            QMessageBox.information(self, ui_text("Quick Export", "クイック出力"), _NO_PRESETS_TEXT())
            return

        folder = QFileDialog.getExistingDirectory(self, ui_text("Select output folder", "出力先のフォルダを選択"), self._export_dir)
        if not folder:
            return
        self._save_export_dir(folder)

        configs: List[_BatchConfig] = []
        for p in checked:
            src_pfx = _BATCH_SRC_PREFIX.get(p.source, p.source.upper())
            if p.source in ("rl", "acc"):
                if p.split_by_star and not p.rl_cat:
                    split_mode = "category"
                    cat_true = cat_standard = cat_tech = True
                else:
                    split_mode = "single"
                    cat_true = p.rl_cat == "true"
                    cat_standard = p.rl_cat == "standard"
                    cat_tech = p.rl_cat == "tech"
            else:
                cat_true = cat_standard = cat_tech = True
                split_mode = "star" if p.split_by_star else "single"
            split_code = {"star": "split", "category": "cat", "single": "single"}.get(split_mode, split_mode)
            batch_label = f"{src_pfx}_{split_code}"
            configs.append(_BatchConfig(
                label=batch_label,
                filename_base=p.filename_base,
                source=p.source,
                show_cleared=not p.uncleared,
                show_nf=True,
                show_unplayed=True,
                show_queued=False,
                cat_true=cat_true,
                cat_standard=cat_standard,
                cat_tech=cat_tech,
                split_mode=split_mode,
                sort_mode=p.sort_mode,
            ))

        folder_path = Path(folder)
        steam_id = self._steam_id
        sigs = self._export_sigs

        dlg = QProgressDialog(ui_text("Starting...", "開始しています..."), ui_text("Cancel", "キャンセル"), 0, len(configs), self)
        dlg.setWindowTitle(ui_text("Quick Export", "クイック出力"))
        dlg.setMinimumWidth(420)
        dlg.setWindowModality(Qt.WindowModality.ApplicationModal)
        dlg.setAutoClose(False)
        dlg.setAutoReset(False)
        dlg.show()
        self._batch_progress_dlg = dlg
        self._btn_quick_export.setEnabled(False)

        def _task() -> None:
            try:
                covers = _pregenerate_covers(configs)
                _run_export_configs(sigs, steam_id, configs, folder_path, covers)
            except Exception as exc:
                sigs.error.emit(str(exc))

        dlg.canceled.connect(lambda: self._btn_quick_export.setEnabled(True))
        threading.Thread(target=_task, daemon=True).start()

    def _batch_export_all(self) -> None:
        """バッチ設定リストの最新データをロードして一括エクスポートする（非同期）。"""
        configs = [c for c in self._batch_configs if c.enabled]
        if not configs:
            QMessageBox.information(
                self, ui_text("Export All", "すべて出力"),
                ui_text("No items checked in batch queue.", "Batch のキューにチェックした項目がありません。")
                if self._batch_configs else ui_text("Batch queue is empty.", "Batch のキューが空です。"))
            return

        folder = QFileDialog.getExistingDirectory(self, ui_text("Select output folder", "出力先のフォルダを選択"), self._export_dir)
        if not folder:
            return
        self._save_export_dir(folder)

        folder_path = Path(folder)
        steam_id = self._steam_id
        sigs = self._export_sigs

        dlg = QProgressDialog(ui_text("Starting...", "開始しています..."), ui_text("Cancel", "キャンセル"), 0, len(configs), self)
        dlg.setWindowTitle(ui_text("Batch Export", "Batch 出力"))
        dlg.setMinimumWidth(420)
        dlg.setWindowModality(Qt.WindowModality.ApplicationModal)
        dlg.setAutoClose(False)
        dlg.setAutoReset(False)
        dlg.show()
        self._batch_progress_dlg = dlg
        self._btn_batch_export_all.setEnabled(False)

        def _task() -> None:
            try:
                covers = _pregenerate_covers(configs)
                _run_export_configs(sigs, steam_id, configs, folder_path, covers)
            except Exception as exc:
                sigs.error.emit(str(exc))

        dlg.canceled.connect(lambda: self._btn_batch_export_all.setEnabled(True))
        threading.Thread(target=_task, daemon=True).start()

    # ──────────────────────────────────────────────────────────────────────────
    # カバー画像プレビュー
    # ──────────────────────────────────────────────────────────────────────────

    def _show_bplist_covers_dialog(
        self,
        title: str,
        folder: str,
        filenames: List[str],
        errors: List[str],
    ) -> None:
        """書き出した bplist のカバー画像一覧ダイアログを表示する。"""
        show_bplist_covers_dialog(self, title, folder, filenames, errors)

    def _show_cover_preview(self) -> None:
        """出力フォルダを選択して .bplist ファイルのカバー画像を一覧表示する。"""
        folder = QFileDialog.getExistingDirectory(
            self, "Select export folder to preview", self._export_dir
        )
        if not folder:
            return
        bplist_files = sorted(f.name for f in Path(folder).glob("*.bplist"))
        if not bplist_files:
            QMessageBox.information(self, ui_text("Preview", "プレビュー"), ui_text("No .bplist files found in the selected folder.", "選択したフォルダに .bplist ファイルがありません。"))
            return
        self._show_bplist_covers_dialog(f"Cover Preview — {Path(folder).name}", folder, bplist_files, [])

    def _scroll_table_to_top(self) -> None:
        """現在の一覧テーブルを先頭行へスクロールする。"""
        self._table.scrollToTop()

    def _scroll_table_to_bottom(self) -> None:
        """現在の一覧テーブルを最終行へスクロールする。"""
        self._table.scrollToBottom()

    def eventFilter(self, obj, event) -> bool:  # type: ignore[override]
        """テキスト入力欄以外にフォーカスがある時、↑↓等で選択行を移動する。"""
        if event.type() == QEvent.Type.Resize and obj is getattr(self, "_preview_text_col", None):
            # 分割位置の変更などで説明の欄の幅が変わったら、翻訳のボタンの並びを合わせる
            self._fit_mtran_status_layout()
        if event.type() == QEvent.Type.KeyPress and self.isActiveWindow():
            focus = QApplication.focusWidget()
            key = event.key()
            if key == Qt.Key.Key_M:
                if (
                    event.modifiers() == Qt.KeyboardModifier.NoModifier
                    and not event.isAutoRepeat()
                    and QApplication.activeWindow() is self
                    and QApplication.activeModalWidget() is None
                    and QApplication.activePopupWidget() is None
                    and not self._is_text_input_focus(focus)
                    and self._open_selected_memo()
                ):
                    return True
                return super().eventFilter(obj, event)
            # Maps 一覧表示中は Enter でダウンロード、Delete で削除する。
            # 一覧テーブルは NoFocus なのでフォーカス位置では判定できず、
            # 代わりに「入力系ウィジェットにフォーカスが無いこと」を条件にする。
            # 右上のプレビュー欄（説明文・リンクボタン・翻訳スイッチ）は Enter / Delete を
            # 使わないので、そこにフォーカスがあっても一覧の操作として扱う。
            if key in (Qt.Key.Key_Return, Qt.Key.Key_Enter, Qt.Key.Key_Delete):
                in_preview = focus is not None and self._preview_pane.isAncestorOf(focus)
                in_table = focus is not None and self._table.isAncestorOf(focus)
                if (
                    self._table is self._maps_table
                    # 右クリックメニュー・ダイアログを開いている間はそちらに渡す
                    and QApplication.activeWindow() is self
                    and QApplication.activeModalWidget() is None
                    and QApplication.activePopupWidget() is None
                    and not self._is_text_input_focus(focus)
                    and not self._is_link_selected(focus, key)
                    and not isinstance(focus, QAbstractItemView)
                    # 行のボタン（メモ・DL・Del）は一覧の一部として扱う
                    and (in_preview or in_table or not isinstance(focus, QAbstractButton))
                ):
                    # キー操作は連打されるので結果ダイアログは出さない。
                    if key == Qt.Key.Key_Delete:
                        self._delete_selected_entries(show_dialogs=False)
                    else:
                        self._download_selected_entries(show_dialogs=False)
                    return True
                return super().eventFilter(obj, event)
            # 右クリックメニューなどを開いている間は、↑↓ をそちらの項目選びに渡す
            if QApplication.activePopupWidget() is not None or QApplication.activeModalWidget() is not None:
                return super().eventFilter(obj, event)
            # コンボ・スピン・別のリスト系は ↑↓等をそちら自身が使うので一切奪わない。
            if isinstance(focus, (QComboBox, QAbstractSpinBox, QAbstractItemView)):
                return super().eventFilter(obj, event)
            # 単一行テキスト入力欄では ↑↓/PageUp/PageDown は未使用のため一覧移動に流用する。
            # ただし Home/End はテキストカーソル移動に使われるので奪わない。
            if isinstance(focus, QLineEdit) and key in (Qt.Key.Key_Home, Qt.Key.Key_End):
                return super().eventFilter(obj, event)
            if self._handle_navigation_key(key):
                if isinstance(focus, QLineEdit):
                    # テキストボックスから一覧を動かしたら、テキストボックスのフォーカスを外す。
                    # 続けて押す Enter（DL）・Delete（削除）・M（メモ）を一覧の操作にするため
                    focus.clearFocus()
                return True
        return super().eventFilter(obj, event)

    @staticmethod
    def _is_text_input_focus(focus) -> bool:
        """文字の入力・選択に使うウィジェットか。読み取り専用の説明文（QTextBrowser など）は含めない。"""
        if isinstance(focus, (QLineEdit, QComboBox, QAbstractSpinBox)):
            return True
        if isinstance(focus, (QTextEdit, QPlainTextEdit)):
            return not focus.isReadOnly()
        return False

    @staticmethod
    def _is_link_selected(focus, key) -> bool:
        """説明文で Tab によりリンクを選んでいる時の Enter はリンクを開く操作として残す。"""
        if not isinstance(focus, QTextBrowser) or key == Qt.Key.Key_Delete:
            return False
        cursor = focus.textCursor()
        return cursor.hasSelection() and cursor.charFormat().isAnchor()

    def _open_selected_memo(self) -> bool:
        """表示中の一覧で選択した譜面のメモを開く。"""
        table = self._table
        if not table.isVisible():
            return False
        rows = table.selectionModel().selectedRows()
        row = rows[0].row() if len(rows) == 1 else table.currentRow()
        if not any(index.row() == row for index in rows) or table.isRowHidden(row):
            return False
        item = table.item(row, _COL_SONG)
        entry = item.data(Qt.ItemDataRole.UserRole) if item is not None else None
        if not isinstance(entry, MapEntry):
            return False
        return self._edit_memo(entry, show_unavailable=False)

    def _handle_navigation_key(self, key) -> bool:
        """行移動系キーを処理し、扱ったら True を返す。"""
        if key == Qt.Key.Key_Up:
            self._move_selection(-1)
        elif key == Qt.Key.Key_Down:
            self._move_selection(1)
        elif key == Qt.Key.Key_PageUp:
            self._move_selection(-10)
        elif key == Qt.Key.Key_PageDown:
            self._move_selection(10)
        elif key == Qt.Key.Key_Home:
            self._move_selection_to_edge(top=True)
        elif key == Qt.Key.Key_End:
            self._move_selection_to_edge(top=False)
        else:
            return False
        return True

    def _move_selection(self, delta: int) -> None:
        """選択行（カーソル）を delta 行ぶん上下へ移動して可視化する。"""
        table = self._table
        row_count = table.rowCount()
        if row_count <= 0:
            return
        selected = sorted({idx.row() for idx in table.selectionModel().selectedRows()})
        if selected:
            current = selected[-1] if delta > 0 else selected[0]
            target = current + delta
        else:
            target = 0 if delta > 0 else row_count - 1
        self._select_single_row(max(0, min(row_count - 1, target)))

    def _move_selection_to_edge(self, top: bool) -> None:
        """選択行を一覧の先頭または末尾へ移動する。"""
        table = self._table
        row_count = table.rowCount()
        if row_count <= 0:
            return
        self._select_single_row(0 if top else row_count - 1)

    def _select_single_row(self, target: int) -> None:
        """指定行だけを選択し、画面内へスクロールする。"""
        table = self._table
        table.clearSelection()
        table.selectRow(target)
        first = next((c for c in range(table.columnCount()) if not table.isColumnHidden(c)), 0)
        table.setCurrentCell(target, first)
        table.scrollTo(
            table.model().index(target, first if table.isColumnHidden(_COL_SONG) else _COL_SONG),
            QAbstractItemView.ScrollHint.EnsureVisible,
        )

    def _custom_levels_dir(self) -> Path:
        """設定済み Beat Saber フォルダから CustomLevels ディレクトリを組み立てる。"""
        beatsaber_dir = load_beatsaber_dir().strip()
        if not beatsaber_dir:
            return Path()
        return Path(beatsaber_dir) / "Beat Saber_Data" / "CustomLevels"

    def _refresh_installed_levels_cache(self, force: bool = False) -> None:
        """CustomLevels 一覧を走査してインストール済み譜面キャッシュを更新する。"""
        if self._install_check_fixed and not force:
            return
        custom_levels_dir = self._custom_levels_dir()
        cache_key = str(custom_levels_dir)
        if not force and cache_key == self._installed_beatsaber_dir:
            return

        installed_keys: set[str] = set()
        installed_dirs: Dict[str, Path] = {}
        all_dirs: Dict[str, List[Path]] = {}
        if custom_levels_dir.is_dir():
            try:
                for child in custom_levels_dir.iterdir():
                    if not child.is_dir():
                        continue
                    match = re.match(r"^([0-9A-Za-z]+)(?:\s*[\(\[]|$)", child.name.strip())
                    if match:
                        beatsaver_key = match.group(1).lower()
                        installed_keys.add(beatsaver_key)
                        installed_dirs[beatsaver_key] = child
                        all_dirs.setdefault(beatsaver_key, []).append(child)
            except Exception:
                installed_keys = set()
                installed_dirs = {}
                all_dirs = {}
            # 更新の有無を見るための SongCore のハッシュ一覧（CustomLevels の2つ上が Beat Saber フォルダ）
            self._installed_hash_cache.load_songcore(custom_levels_dir.parent.parent)

        self._installed_beatsaber_dir = cache_key
        self._installed_level_keys = installed_keys
        self._installed_level_dirs = installed_dirs
        self._installed_level_all_dirs = all_dirs

    @contextmanager
    def _fixed_install_state(self, check: bool = True):
        """多くの行を続けて処理する間、CustomLevels の設定を最初の 1 回だけ調べる（1 行ごとに設定ファイルを開かない）。

        check=False は、続きを処理するときに使う（調べ直さない）。
        """
        if check:
            self._refresh_installed_levels_cache()
        before, self._install_check_fixed = self._install_check_fixed, True
        try:
            yield
        finally:
            self._install_check_fixed = before

    def _is_beatsaver_entry_installed(self, entry: MapEntry) -> bool:
        """BeatSaver entry がローカル Beat Saber に導入済みか判定する。"""
        beatsaver_key = str(entry.beatsaver_key or "").strip().lower()
        if not beatsaver_key:
            return False
        self._refresh_installed_levels_cache()
        if not self._installed_beatsaber_dir:
            return False
        return beatsaver_key in self._installed_level_keys

    def _is_beatsaver_entry_outdated(self, entry: MapEntry, compute: bool = False) -> bool:
        """入っている版が BeatSaver の最新（entry.song_hash）と違うか。

        compute=False（一覧の表示）では、ハッシュの計算が要るフォルダは別スレッドに回し、
        分かるまでは「更新あり」にしない。計算が終わると該当の行を描き直す。
        """
        if entry.source != "beatsaver" or not self._is_beatsaver_entry_installed(entry):
            return False
        beatsaver_key = str(entry.beatsaver_key or "").strip().lower()
        dirs = self._installed_level_all_dirs.get(beatsaver_key)
        if not dirs:
            single = self._installed_level_dirs.get(beatsaver_key)
            dirs = [single] if single is not None else []
        hashes = [self._installed_hash_cache.hash_of(d, compute=compute) for d in dirs]
        if not compute and any(h is None for h in hashes):
            self._start_hash_worker_soon()
        return installed_maps.is_outdated(hashes, entry.song_hash or "")

    def _start_hash_worker_soon(self) -> None:
        if self._hash_worker is None and not self._hash_worker_timer.isActive():
            QTimer.singleShot(0, self._start_hash_worker)

    def _start_hash_worker(self) -> None:
        if self._hash_worker is not None:
            return
        dirs = self._installed_hash_cache.take_pending()
        if not dirs:
            return
        cache = self._installed_hash_cache

        def _run() -> None:
            # 別スレッドで動く（Qt の部品には触らない）
            for level_dir in dirs:
                cache.hash_of(level_dir, compute=True)
            cache.save()

        self._hash_worker_dirs = dirs
        self._hash_worker = threading.Thread(target=_run, daemon=True)
        self._hash_worker.start()
        self._hash_worker_timer.start()

    def _poll_hash_worker(self) -> None:
        worker = self._hash_worker
        if worker is None:
            self._hash_worker_timer.stop()
            return
        if worker.is_alive():
            return
        self._hash_worker = None
        self._hash_worker_timer.stop()
        dirs = self._hash_worker_dirs
        self._hash_worker_dirs = []
        keys: set[str] = set()
        for level_dir in dirs:
            match = re.match(r"^([0-9A-Za-z]+)", level_dir.name.strip())
            if match:
                keys.add(match.group(1).lower())
        hashes = {
            (e.song_hash or "").upper()
            for e in list(self._maps_all_entries) + list(self._all_entries)
            if e.source == "beatsaver" and str(e.beatsaver_key or "").strip().lower() in keys and e.song_hash
        }
        if hashes:
            self._refresh_rows_for_hashes(hashes)
            selected = self._selected_entry()
            if selected is not None and (selected.song_hash or "").upper() in hashes:
                self._btn_preview_download.setEnabled(self._can_download_beatsaver_entry(selected))
                self._set_preview_download_outdated(self._is_beatsaver_entry_outdated(selected))
        # 描き直しの間に新しく見つかった計算待ちがあれば続ける
        self._start_hash_worker_soon()

    def _oneclick_sort_item(self, entry: MapEntry) -> "_NumItem":
        """DL 列の並べ替え用の値：未ダウンロード 0・更新あり 0.5・ダウンロード済み 1。"""
        if self._is_beatsaver_entry_outdated(entry):
            item = _NumItem("", 0.5)
            set_tooltip(item, "Update available", "更新あり")
        elif self._is_beatsaver_entry_installed(entry):
            item = _NumItem("", 1.0)
            set_tooltip(item, "Downloaded", "ダウンロード済み")
        else:
            item = _NumItem("", 0.0)
            set_tooltip(item, "Not downloaded", "未ダウンロード")
        return item

    def _set_preview_download_outdated(self, outdated: bool) -> None:
        """譜面詳細の DL ボタンを、更新ありのときは更新のアイコンにする。"""
        button = self._btn_preview_download
        if bool(button.property("mbss_outdated")) == outdated:
            return
        button.setProperty("mbss_outdated", outdated)
        if outdated:
            button.setIcon(_update_download_icon())
            set_tooltip(button, "Update available: overwrite with the latest version", "更新あり：最新バージョンで上書きします")
        else:
            button.setIcon(QIcon(str(RESOURCES_DIR / "onclick_download.png")))
            set_tooltip(button, "OneClickDownload", "OneClickDownload でダウンロードします")

    def _make_oneclick_button(self, entry: MapEntry) -> QWidget:
        """BeatSaver 行用の OneClickDownload ボタンセルを生成する。"""
        button = QPushButton("")
        button.setIcon(QIcon(str(RESOURCES_DIR / "onclick_download.png")))
        icon_edge = max(26, min(self._row_height - 6, 30))
        button.setIconSize(QSize(icon_edge, icon_edge))
        button.setFixedWidth(34)
        button.setFixedHeight(max(28, self._row_height))
        button.setFlat(True)
        button.setStyleSheet(
            "QPushButton { padding: 0px; border: none; background: transparent; }"
            "QPushButton:disabled { border: none; background: transparent; }"
        )
        # 一覧は NoFocus。行のボタンもフォーカスを取らないようにし、押した後も Enter / Delete を一覧の操作にする
        button.setFocusPolicy(Qt.FocusPolicy.NoFocus)
        button.clicked.connect(lambda _checked=False, current_entry=entry: self._download_beatsaver_entry(current_entry))

        has_download = bool(entry.beatsaver_download_url)
        has_beatsaber_dir = bool(load_beatsaber_dir().strip())
        installed = has_download and self._is_beatsaver_entry_installed(entry)
        outdated = installed and self._is_beatsaver_entry_outdated(entry)
        button.setEnabled(has_download and (not installed or outdated))
        if outdated:
            button.setIcon(_update_download_icon())
        if not has_download:
            set_tooltip(button, "OneClickDownload unavailable", "OneClickDownload を利用できません")
        elif outdated:
            set_tooltip(
                button,
                "Update available (Enter)\nThe map was updated on BeatSaver. Overwrite the installed version with the latest",
                "更新あり (Enter)\nBeatSaver でマップが更新されています。インストールされているバージョンを最新バージョンで上書きします",
            )
        elif installed:
            set_tooltip(button, "Already installed in Beat Saber", "Beat Saber にインストール済みです")
        elif not has_beatsaber_dir:
            set_tooltip(
                button,
                "OneClickDownload (Enter)\nBeat Saber folder not set; install state not checked",
                "OneClickDownload でダウンロード (Enter)\nBeat Saber フォルダが未設定のため、インストール状況は未確認です",
            )
        else:
            set_tooltip(button, "OneClickDownload (Enter)", "OneClickDownload でダウンロード (Enter)")
        container = QWidget()
        container.setProperty("mbss_cell_widget", True)
        container.setStyleSheet("QWidget[mbss_cell_widget=true] { background: transparent; }")
        container.setFixedHeight(self._row_height)
        layout = QHBoxLayout(container)
        layout.setContentsMargins(0, 0, 0, 0)
        layout.setSpacing(0)
        layout.addWidget(button, 0, Qt.AlignmentFlag.AlignCenter)
        return container

    def _make_delete_button(self, entry: MapEntry) -> QWidget:
        """BeatSaver 行用の削除ボタンセルを生成する。"""
        button = QPushButton("")
        button.setIcon(QIcon(str(RESOURCES_DIR / "trash.png")))
        icon_edge = max(18, min(self._row_height - 6, 30))
        button.setIconSize(QSize(icon_edge, icon_edge))
        button.setFixedWidth(34)
        button.setFixedHeight(max(22, self._row_height))
        button.setFlat(True)
        button.setStyleSheet(
            "QPushButton { padding: 0px; border: none; background: transparent; }"
            "QPushButton:disabled { border: none; background: transparent; }"
        )
        # 一覧は NoFocus。行のボタンもフォーカスを取らないようにし、押した後も Enter / Delete を一覧の操作にする
        button.setFocusPolicy(Qt.FocusPolicy.NoFocus)
        button.clicked.connect(lambda _checked=False, current_entry=entry: self._delete_beatsaver_entry(current_entry))

        installed = self._can_delete_beatsaver_entry(entry)
        button.setEnabled(installed)
        if installed:
            set_tooltip(button, "Delete(Del)", "削除(Del)")
        else:
            set_tooltip(button, "Delete(Del)\nDelete unavailable", "削除(Del)\n削除できません")
        container = QWidget()
        container.setProperty("mbss_cell_widget", True)
        container.setStyleSheet("QWidget[mbss_cell_widget=true] { background: transparent; }")
        container.setFixedHeight(self._row_height)
        layout = QHBoxLayout(container)
        layout.setContentsMargins(0, 0, 0, 0)
        layout.setSpacing(0)
        layout.addWidget(button, 0, Qt.AlignmentFlag.AlignCenter)
        return container

    # ── MapMemo のメモ ──

    def _refresh_memo_index(self) -> None:
        """MapMemo フォルダを1回列挙して索引を作り直し、生成済みの鉛筆ボタンへ反映する。"""
        beatsaber_dir = load_beatsaber_dir().strip()
        memo_dir = map_memo.memo_dir_for(beatsaber_dir) if beatsaber_dir else None
        index: Dict[str, List[map_memo.MemoFile]] = {}
        error = ""
        if memo_dir is not None:
            try:
                index = map_memo.scan_memo_dir(memo_dir)
            except OSError as exc:
                error = str(exc)
        self._memo_dir = memo_dir
        self._memo_index = index
        self._reload_reweights()
        self._memo_index_error = error
        # 変わっていない曲の本文だけ、読んだものを使い回す
        self._memo_states = {
            song_hash: cached for song_hash, cached in self._memo_states.items()
            if index.get(song_hash) == cached[0]
        }
        self._memo_search_texts = {
            song_hash: found for song_hash, found in self._memo_search_texts.items()
            if index.get(song_hash) == found[0]
        }
        for table in (self._snapshot_table, self._maps_table):
            for button in table.findChildren(_MemoButton):
                self._update_memo_button(button)

    def _memo_state_for(self, song_hash: str) -> map_memo.MemoState:
        """索引の1曲分の本文を読む（読んだものは索引が変わるまで使い回す）。"""
        if self._memo_index_error:
            return map_memo.MemoState(
                map_memo.STATUS_BROKEN,
                reason=f"The MapMemo folder cannot be read: {self._memo_index_error}",
                reason_ja=f"MapMemo フォルダを読み込めません。\n{self._memo_index_error}",
            )
        files = self._memo_index.get(song_hash)
        if not files:
            return map_memo.MemoState(map_memo.STATUS_NONE)
        cached = self._memo_states.get(song_hash)
        if cached is not None:
            return cached[1]
        state = map_memo.load_files(files)
        # 使用中などで一時的に読めなかった結果は使い回さない
        if state.raw or state.status == map_memo.STATUS_DUPLICATE:
            self._memo_states[song_hash] = (files, state)
        return state

    def _memo_search_texts_for(self, song_hash: str) -> Tuple[str, ...]:
        """検索の対象にする本文（重複は全件、破損・メモ無しは空）。索引が変わるまで使い回す。"""
        files = self._memo_index.get(song_hash)
        if not files:
            return ()
        cached = self._memo_search_texts.get(song_hash)
        if cached is not None:
            return cached[1]
        if len(files) == 1:
            states = [self._memo_state_for(song_hash)]
        else:
            # 重複は検索のためだけに1件ずつ読む（編集はさせない）
            states = [map_memo.load_files([memo_file]) for memo_file in files]
        texts = tuple(
            map_memo.searchable_text(state.text) for state in states if state.status == map_memo.STATUS_OK
        )
        # 使用中などで一時的に読めなかった結果は使い回さない
        if all(state.raw for state in states):
            self._memo_search_texts[song_hash] = (files, texts)
        return texts

    def _update_memo_search_notice(self, searching: bool) -> None:
        """メモを読めないために検索結果が 0 件になるとき、その理由を検索欄に出す。"""
        reason = None
        if searching:
            if self._memo_dir is None:
                reason = (
                    "Set the Beat Saber folder to search memos.",
                    "Beat Saber フォルダが未設定のため、メモを検索できません",
                )
            elif self._memo_index_error:
                reason = (
                    f"Cannot search memos because the memo folder cannot be read.\n{self._memo_index_error}",
                    f"メモのフォルダを読み込めないため、検索できません\n{self._memo_index_error}",
                )
            elif not self._memo_index:
                reason = (f"No memos found.\n{self._memo_dir}", f"メモがありません\n{self._memo_dir}")
        self._memo_search_warning.setVisible(bool(reason))
        if reason:
            english, japanese = map(_plain_tooltip, reason)
            set_tooltip(self._memo_search_warning, english, japanese)
            set_tooltip(self._memo_search_edit, english, japanese)
        else:
            set_tooltip(self._memo_search_warning, "", "")
            set_tooltip(self._memo_search_edit, *_MEMO_SEARCH_TOOLTIP)

    # ── ★の増減 ──

    def _reload_reweights(self) -> None:
        """リウェイトの記録と★を読み直す（変わっていないファイルは読まない）。変わったら★の増減の列も入れ直す。"""
        charts, stars = load_charts(_CACHE_DIR), load_stars(_CACHE_DIR)
        changed = charts != self._reweight_charts or stars != self._reweight_stars
        self._reweight_charts, self._reweight_stars = charts, stars
        self._update_reweight_periods()
        if changed and self._reweight_period():
            # 並べ替えの途中で呼ばれることがあるため、後で入れ直す
            QTimer.singleShot(0, self, self._apply_star_delta_period)

    def _update_reweight_periods(self) -> None:
        """時期の選択肢を保存済みの記録に合わせる。選択中の時期は保つ。"""
        combo = self._reweight_combo
        current = combo.currentData() or ""
        items = [(ui_text("None", "指定なし"), "")]
        for period, is_global in load_periods(_CACHE_DIR):
            if period == PPV3_PERIOD:
                items.append(("v3", period))
                continue
            year, month = period.split("-")
            label = ui_text(period, f"{year}年{int(month)}月")
            if is_global:
                label += ui_text(" (global)", "（全体）")
            items.append((label, period))
        if items == [(combo.itemText(i), combo.itemData(i)) for i in range(combo.count())]:
            return
        combo.blockSignals(True)
        combo.clear()
        for label, period in items:
            combo.addItem(label, period)
        index = combo.findData(current)
        combo.setCurrentIndex(max(0, index))
        combo.blockSignals(False)
        if current and index < 0:
            self._apply_star_delta_period()

    def _reweight_period(self) -> str:
        return self._reweight_combo.currentData() or ""

    def _entry_star_delta(self, entry: MapEntry) -> Optional[float]:
        period = self._reweight_period()
        if not period:
            return None
        return star_delta(self._reweight_charts, self._reweight_stars, period,
                          entry.song_hash, entry.mode, entry.difficulty)

    def _update_star_delta_header(self, table: QTableWidget) -> None:
        item = table.horizontalHeaderItem(_STAR_DELTA_COL)
        label = self._reweight_combo.currentText()
        set_tooltip(item, f"ScoreSaber ★ change: {label}", f"ScoreSaber の★の増減: {label}")
        if item.icon().isNull():
            item.setIcon(QIcon(str(RESOURCES_DIR / "scoresaber_logo.svg")))

    def _update_star_delta_column(self, table: QTableWidget) -> None:
        shown = bool(self._reweight_period())
        if shown == table.isColumnHidden(_STAR_DELTA_COL):
            # 右端の列は伸縮の対象で、列を足し引きすると Qt が以前の幅に戻すため、ほかの列の幅を保つ
            widths = self._column_widths(table)
            table.setColumnHidden(_STAR_DELTA_COL, not shown)
            self._place_star_delta_column(table, shown)
            for col, width in enumerate(widths):
                if width and table.columnWidth(col) != width:
                    table.setColumnWidth(col, width)
        if shown:
            self._update_star_delta_header(table)

    def _apply_star_delta_period(self) -> None:
        """選んだ時期を両方の一覧に反映する。行は作り直さず、★の増減の列だけを入れ替える。"""
        if not hasattr(self, "_maps_table"):
            return
        period = self._reweight_period()
        if not period:
            self._star_delta_sorts.clear()
        for table, screen in ((self._snapshot_table, "snapshot"), (self._maps_table, "maps")):
            self._update_star_delta_column(table)
            header = table.horizontalHeader()
            if not period:
                if header.sortIndicatorSection() == _STAR_DELTA_COL:
                    mode = self._maps_sort_mode if screen == "maps" else self._snapshot_sort_mode
                    column, order = _sort_indicator_from_mode(mode, self._column_service(screen))
                    header.setSortIndicator(column, order)
                    if column < 0:  # プレイリストの曲順に戻す
                        if table is self._table:
                            self._refresh_table(self._filtered)
                        else:
                            # 裏の表は、タブを切り替えたときに描き直す
                            self._snapshot_refilter_needed = True
                continue
            rendering = table in self._render_jobs
            if not rendering:
                table.setSortingEnabled(False)  # 値を入れる間に行が移動しないようにする
            for row in range(table.rowCount()):
                song_item = table.item(row, _COL_SONG)
                if song_item is not None:
                    self._set_star_delta_item(table, row, song_item.data(Qt.ItemDataRole.UserRole))
            if not rendering:
                table.setSortingEnabled(True)
                self._schedule_hydrate(table)
        self._update_sort_label()

    def _set_star_delta_item(self, table: QTableWidget, row: int, entry: MapEntry) -> None:
        table.setItem(row, _STAR_DELTA_COL, _StarDeltaItem(self._entry_star_delta(entry), entry.song_name))

    def _capture_memo_sort_keys(self, table: QTableWidget) -> None:
        """表の全行について、今の索引での Memo 列の並べ替えの値を控える。"""
        keys: Dict[str, Tuple[int, int]] = {}
        for entry in self._memo_sort_entries.get(table, []):
            song_hash = map_memo.normalize_hash(entry.song_hash)
            files = self._memo_index.get(song_hash) if song_hash is not None else None
            if song_hash is not None and files and song_hash not in keys:
                keys[song_hash] = map_memo.sort_key(files, self._memo_state_for(song_hash))
        self._memo_sort_keys[table] = keys

    def _update_preview_reweights(self) -> None:
        """譜面詳細のリウェイト履歴を、選択中の譜面と表示の設定に合わせる。"""
        entry = getattr(self, "_preview_entry", None)
        if entry is None or not self._show_reweights:
            self._preview_reweights.set_history({})
            return
        self._preview_reweights.set_history(
            reweight_history(_CACHE_DIR, entry.song_hash, entry.mode),
            chart_history(_CACHE_DIR, entry.song_hash, entry.mode))

    def _apply_reweight_setting(self) -> None:
        """設定の ON/OFF を、開いている画面の詳細欄と鉛筆ボタンに反映する。"""
        self._show_reweights = ss_reweight_history.load_show()
        self._update_preview_reweights()
        for button in self.findChildren(_MemoButton):
            self._update_memo_button(button)

    def _set_memo_sort_values(self, table: QTableWidget, order: Qt.SortOrder) -> None:
        """Memo 列の各セルへ、_sort_entries での順位を並べ替えの値として入れる。"""
        is_desc = order == Qt.SortOrder.DescendingOrder
        ordered = _sort_entries(
            self._memo_sort_entries.get(table, []),
            "memo_desc" if is_desc else "memo_asc",
            memo_keys=self._memo_sort_keys.get(table),
        )
        ranks = {id(entry): float(rank) for rank, entry in enumerate(ordered)}
        # Qt の降順は比較が反転するので、値の符号も反転しておく
        sign = -1.0 if is_desc else 1.0
        for row in range(table.rowCount()):
            song_item = table.item(row, _COL_SONG)
            memo_item = table.item(row, _COL_MEMO)
            if song_item is None or not isinstance(memo_item, _NumItem):
                continue  # 分割描画の途中でまだ無い行は、描画の最後に入れる
            memo_item._v = sign * ranks.get(id(song_item.data(Qt.ItemDataRole.UserRole)), float(len(ranks)))

    def _displayed_entries(self) -> List[MapEntry]:
        """表示中の表の行を、上から順に返す。Export はこの順のまま出す。"""
        table = self._table
        while table in self._render_jobs:  # 描いている途中なら、描き終えて並べ替えた後の行を使う
            self._run_render_job(table, self._render_jobs[table])
        entries: List[MapEntry] = []
        for row in range(table.rowCount()):
            item = table.item(row, _COL_SONG)
            entry = item.data(Qt.ItemDataRole.UserRole) if item is not None else None
            if isinstance(entry, MapEntry):
                entries.append(entry)
        return entries

    def _memo_button_at(self, table: QTableWidget, row: int) -> Optional[_MemoButton]:
        container = table.cellWidget(row, _COL_MEMO)
        return container.findChild(_MemoButton) if container is not None else None

    def _make_memo_button(self, entry: MapEntry) -> QWidget:
        """メモを作成・更新する鉛筆ボタンセルを生成する。"""
        button = _MemoButton(entry)
        # 最小行高でも右下の★の下端がセルの外に出ないようにする。
        icon_edge = min(self._row_height - 2, max(18, min(self._row_height - 6, 30)))
        button.setIconSize(QSize(icon_edge, icon_edge))
        button.setFixedWidth(34)
        button.setFixedHeight(self._row_height)
        button.setFlat(True)
        button.setAccessibleName("Memo")
        button.setStyleSheet(
            "QPushButton { padding: 0px; border: none; background: transparent; }"
            "QPushButton:disabled { border: none; background: transparent; }"
        )
        # 一覧は NoFocus。行のボタンもフォーカスを取らないようにし、押した後も Enter / Delete を一覧の操作にする
        button.setFocusPolicy(Qt.FocusPolicy.NoFocus)
        button.clicked.connect(lambda _checked=False, current_entry=entry: self._edit_memo(current_entry))
        self._update_memo_button(button)
        container = QWidget()
        container.setProperty("mbss_cell_widget", True)
        container.setStyleSheet("QWidget[mbss_cell_widget=true] { background: transparent; }")
        container.setFixedHeight(self._row_height)
        layout = QHBoxLayout(container)
        layout.setContentsMargins(0, 0, 0, 0)
        layout.setSpacing(0)
        layout.addWidget(button, 0, Qt.AlignmentFlag.AlignCenter)
        return container

    def _update_memo_button(self, button: _MemoButton) -> None:
        """メモの有無・編集できるかを鉛筆ボタンの見た目とツールチップへ反映する。"""
        song_hash = map_memo.normalize_hash(button.entry.song_hash)
        has_memo = False
        enabled = False
        memo_body = False
        if song_hash is None:
            tooltip = ("Memo unavailable (no valid map hash)", "メモを編集できません（マップのハッシュが無効です）")
        elif self._memo_dir is None:
            tooltip = ("Memo unavailable (Beat Saber folder not set)", "メモを編集できません（Beat Saber フォルダが未設定です）")
        else:
            enabled = True
            state = self._memo_state_for(song_hash)
            if not state.editable:
                # ファイルはあるので「ある」の表示にし、押したら編集できない理由を出す
                has_memo = bool(self._memo_index.get(song_hash))
                tooltip = (state.reason, state.reason_ja)
            elif map_memo.is_blank(state.text):
                tooltip = ("Add memo", "メモを追加")
            else:
                has_memo = memo_body = True
                tooltip = (state.text, state.text)
        # ★と矢印は「リウェイト履歴の表示」が OFF でも付ける（履歴の文面だけを隠す）
        marks = (lookup_history(self._reweight_charts, self._reweight_stars, song_hash, button.entry.mode)
                 if song_hash else {})
        rows = marks if self._show_reweights else {}
        # 挿入済みの行は本文に表示される。新たな変更があれば最新の推移を表示する。
        # この行の譜面の難易度の行だけを太字にする
        selected = button.entry.difficulty.replace("Plus", "+")
        lines = []
        for name, parts in rows.items():
            if memo_body and in_memo(tooltip[0], name, parts):
                continue
            line = html.escape(SHORT_NAMES[name] + "→".join(parts))
            lines.append(f"<b>{line}</b>" if name == selected else line)
        history = "\n".join(lines)
        trend = (star_trend(marks[selected], lookup_chart(self._reweight_charts, song_hash, button.entry.mode)
                            .get(selected)) if selected in marks else 0)
        view = (has_memo, enabled, tooltip, memo_body, is_dark(), bool(marks), history, trend)
        if button.view == view:
            return
        button.view = view
        button.setEnabled(enabled)
        button.setIcon(_memo_icon(has_memo, is_dark(), bool(marks), trend))
        english, japanese = tooltip
        # 見出しと状態メッセージはプレーン、メモ本文だけ MapMemo の装飾を解釈する
        if memo_body:
            base = QToolTip.font().pointSizeF()
            body = lambda text: display_html(text, base if base > 0 else 9.0)
        else:
            body = _plain_tooltip
        # history は太字のタグを含むエスケープ済みの HTML
        history_block = lambda heading: (
            f'<div style="white-space: pre-wrap;">{heading}\n{history}</div>' if history else "")
        set_tooltip(
            button,
            _plain_tooltip("Memo(m)") + body(english) + history_block("[Reweight history]"),
            _plain_tooltip("メモ(m)") + body(japanese) + history_block("【リウェイト履歴】"),
        )

    def _edit_memo(self, entry: MapEntry, *, show_unavailable: bool = True) -> bool:
        """最新のメモを確認し、編集ダイアログを開けたかを返す。"""
        self._refresh_memo_index()
        song_hash = map_memo.normalize_hash(entry.song_hash)
        if song_hash is None or self._memo_dir is None:
            return False
        info = map_memo.SongInfo(
            song_hash=song_hash,
            song_name=entry.song_name,
            song_author=entry.song_author,
            level_author=entry.mapper,
            bsr_code=entry.beatsaver_key,
        )
        state = map_memo.load_memo(self._memo_dir, song_hash)
        if not state.editable:
            if show_unavailable:
                _memo_message(self, QMessageBox.Icon.Warning, state.reason)
            return False
        dialog = _MemoEditDialog(self._memo_dir, info, state, self)

        if entry.memo_chart_known and entry.mode:
            dialog._memo.ratings = lambda pp_mode: ranked_lines(_CACHE_DIR, song_hash, entry.mode, pp_mode)
        dialog._memo.reweights = lambda: reweight_lines(reweight_history(_CACHE_DIR, entry.song_hash, entry.mode))
        if not dialog.can_edit_safely():
            dialog.deleteLater()
            if show_unavailable:
                _memo_message(
                    self, QMessageBox.Icon.Warning,
                    ui_text("This memo contains characters that cannot be edited here without losing them.",
                            "この画面で編集すると失われる文字が含まれています。"),
                )
            return False
        dialog.exec()
        dialog.deleteLater()
        # 同じハッシュの行は両方のタブにあるので、生成済みのボタンをまとめて更新する
        self._memo_states.pop(song_hash, None)
        self._memo_search_texts.pop(song_hash, None)
        self._refresh_memo_index()
        return True

    def _thumbnail_edge_size(self) -> int:
        """現在の行高に合わせたカバーサムネイルの一辺サイズを返す。"""
        return max(28, min(self._row_height, 128))

    def _set_cover_label_pixmap(self, label: QLabel, pixmap: QPixmap) -> None:
        """指定ラベルへ行高に合うサイズでカバー画像を設定する。"""
        edge = self._thumbnail_edge_size()
        label.setFixedSize(edge, edge)
        label.setPixmap(pixmap)
        label.setText("")

    def _make_cover_cell_widget(self, entry: MapEntry) -> QWidget:
        """カバー画像列に入れるセルウィジェットを生成する。"""
        container = QWidget()
        container.setProperty("mbss_cell_widget", True)
        container.setStyleSheet("QWidget[mbss_cell_widget=true] { background: transparent; }")
        container.setAttribute(Qt.WidgetAttribute.WA_TransparentForMouseEvents, True)
        layout = QHBoxLayout(container)
        layout.setContentsMargins(0, 0, 0, 0)
        layout.setSpacing(0)

        image_label = QLabel()
        image_label.setProperty("cover_url", entry.beatsaver_cover_url)
        image_label.setAlignment(Qt.AlignmentFlag.AlignCenter)
        image_label.setAttribute(Qt.WidgetAttribute.WA_TransparentForMouseEvents, True)
        edge = self._thumbnail_edge_size()
        image_label.setFixedSize(edge, edge)
        image_label.setStyleSheet("background: transparent;")
        layout.addWidget(image_label, 0, Qt.AlignmentFlag.AlignCenter)

        self._set_cover_cell_thumbnail(image_label, entry.beatsaver_cover_url)
        return container

    def _apply_row_height(self, refresh_table: bool = True) -> None:
        """行高変更を両テーブルへ反映し、必要なら再描画する。"""
        for table in (self._snapshot_table, self._maps_table):
            header = table.verticalHeader()
            header.setMinimumSectionSize(0)
            header.setDefaultSectionSize(self._row_height)
            header.setSectionResizeMode(QHeaderView.ResizeMode.Fixed)
            table.setColumnWidth(_COL_COVER, self._thumbnail_edge_size())
        if not refresh_table or not self._filtered:
            return
        selected_entry = self._selected_entry()
        self._thumbnail_cache.clear()
        self._refresh_table(self._filtered)
        self._restore_selected_entry(selected_entry)

    def _restore_selected_entry(self, target: Optional[MapEntry]) -> None:
        """再描画後に指定 entry の選択行を復元する。"""
        if target is None:
            return
        if self._table_render_active:
            self._pending_restore_entry = target
            return
        for row in range(self._table.rowCount()):
            item = self._table.item(row, _COL_SONG)
            if item is None:
                continue
            if item.data(Qt.ItemDataRole.UserRole) is target:
                self._table.selectRow(row)
                self._table.scrollToItem(item, QAbstractItemView.ScrollHint.PositionAtCenter)
                return

    def _refresh_rows_for_hashes(self, song_hashes: set[str]) -> None:
        """指定 song hash 群に該当する行だけを部分更新する。"""
        if not song_hashes:
            return
        mapper_counts = _load_bl_mapper_played_counts_from_cache(self._steam_id)
        if not mapper_counts:
            mapper_counts = _build_bl_mapper_played_counts(self._maps_all_entries)
        self._maps_table._mapper_counts = mapper_counts
        changed_mappers = {
            str(entry.mapper or "").strip()
            for entry in self._maps_all_entries
            if (entry.song_hash or "").upper() in song_hashes and str(entry.mapper or "").strip()
        }
        for table in (self._snapshot_table, self._maps_table):
            # 並べ替え中の列（DL・Del・プレイ日時など）の値を入れ替えると、Qt がその場で行を並べ替え、
            # 同じ行番号に入れるはずのボタンが別の譜面の行に入っていた。更新の間は並べ替えを止める。
            sorting = table.isSortingEnabled()
            table.setSortingEnabled(False)
            try:
                self._refresh_rows_in_table(table, song_hashes, changed_mappers, table._mapper_counts)
            finally:
                table.setSortingEnabled(sorting)

    def _refresh_rows_in_table(
        self,
        table: QTableWidget,
        song_hashes: set[str],
        changed_mappers: set[str],
        mapper_counts: Dict[str, int],
    ) -> None:
        """_refresh_rows_for_hashes の1つの表の分（並べ替えを止めてから呼ぶ）。"""
        for row in range(table.rowCount()):
            item = table.item(row, _COL_SONG)
            if item is None:
                continue
            entry = item.data(Qt.ItemDataRole.UserRole)
            if not isinstance(entry, MapEntry):
                continue
            if (entry.song_hash or "").upper() not in song_hashes and str(entry.mapper or "").strip() not in changed_mappers:
                continue
            if not table.isColumnHidden(_COL_COVER):
                table.setCellWidget(row, _COL_COVER, self._make_cover_cell_widget(entry))
            memo_button = self._memo_button_at(table, row)
            if memo_button is not None:
                self._update_memo_button(memo_button)
            if not table.isColumnHidden(_COL_ONECLICK):
                table.setItem(row, _COL_ONECLICK, self._oneclick_sort_item(entry))
                table.setCellWidget(row, _COL_ONECLICK, self._make_oneclick_button(entry))
            if not table.isColumnHidden(_COL_DELETE):
                delete_sort_val = 1.0 if self._can_delete_beatsaver_entry(entry) else 0.0
                delete_item = _NumItem("", delete_sort_val)
                if delete_sort_val > 0:
                    set_tooltip(delete_item, "Installed", "インストール済み")
                else:
                    set_tooltip(delete_item, "Not installed", "未インストール")
                table.setItem(row, _COL_DELETE, delete_item)
                table.setCellWidget(row, _COL_DELETE, self._make_delete_button(entry))
            self._populate_beatsaver_cells(table, row, entry)
            table.setItem(row, _COL_DURATION, _duration_item(entry.duration_seconds))
            if table is self._maps_table:
                self._populate_service_cells(table, row, entry, mapper_counts)
                continue
            self._populate_metrics(table, row, entry)
            table.setItem(row, _COL_SS_PLAYED, _played_at_item(entry.ss_played_at_ts))
            table.setItem(row, _COL_BL_PLAYED, _played_at_item(entry.bl_played_at_ts))
            table.setItem(row, _COL_ACC_PLAYED, _played_at_item(entry.acc_played_at_ts))
            table.setItem(row, _COL_RL_PLAYED, _played_at_item(entry.rl_played_at_ts))
            has_bl_stats_source = bool(entry.bl_leaderboard_id or entry.beatleader_page_url)
            bl_plays_item = _NumItem(
                str(entry.beatleader_replays_watched) if has_bl_stats_source else MISSING,
                float(entry.beatleader_replays_watched if has_bl_stats_source else -1.0),
            )
            bl_plays_item.setTextAlignment(_ALIGN_RIGHT)
            table.setItem(row, _COL_BL_WATCHED, bl_plays_item)
            mapper_played_value = _bl_mapper_played_count_value(entry, mapper_counts)
            mapper_played_item = _NumItem(
                str(mapper_played_value) if mapper_played_value >= 0 else MISSING,
                float(mapper_played_value),
            )
            mapper_played_item.setTextAlignment(_ALIGN_RIGHT)
            table.setItem(row, _COL_BL_MAPPER_PLAYED, mapper_played_item)
            table.setItem(row, _COL_BL_MAPS_PLAYED, _played_status_item(_bl_effective_played_at_ts(entry), _bl_has_played_score(entry)))

    def _hydrate_visible_row_widgets(self, table: Optional[QTableWidget] = None) -> None:
        """画面内に見えている行の重いセルウィジェットだけ遅延生成する。"""
        target_table = self._table if table is None else table
        row_count = target_table.rowCount()
        if row_count <= 0:
            return
        if not target_table.isVisible() or target_table.viewport().height() <= 0:
            return
        top_row = target_table.rowAt(0)
        if top_row < 0:
            top_row = 0
        bottom_row = target_table.rowAt(target_table.viewport().height() - 1)
        if bottom_row < 0:
            bottom_row = row_count - 1
        start_row = max(0, top_row - 4)
        end_row = min(row_count - 1, bottom_row + 4)
        show_cover = not target_table.isColumnHidden(_COL_COVER)
        show_oneclick = not target_table.isColumnHidden(_COL_ONECLICK)
        show_delete = not target_table.isColumnHidden(_COL_DELETE)

        for row in range(start_row, end_row + 1):
            item = target_table.item(row, _COL_SONG)
            if item is None:
                continue
            entry = item.data(Qt.ItemDataRole.UserRole)
            if not isinstance(entry, MapEntry):
                continue
            if show_cover and target_table.cellWidget(row, _COL_COVER) is None:
                target_table.setCellWidget(row, _COL_COVER, self._make_cover_cell_widget(entry))
            if target_table.cellWidget(row, _COL_MEMO) is None:
                target_table.setCellWidget(row, _COL_MEMO, self._make_memo_button(entry))
            if show_oneclick and target_table.cellWidget(row, _COL_ONECLICK) is None:
                target_table.setCellWidget(row, _COL_ONECLICK, self._make_oneclick_button(entry))
            if show_delete and target_table.cellWidget(row, _COL_DELETE) is None:
                target_table.setCellWidget(row, _COL_DELETE, self._make_delete_button(entry))

    def _on_row_height_up(self) -> None:
        """行高を一段階大きくして保存する。"""
        self._row_height = min(self._row_height + 4, 64)
        self._apply_row_height(refresh_table=True)
        self._save_window_state()

    def _on_row_height_dn(self) -> None:
        """行高を一段階小さくして保存する。"""
        self._row_height = max(self._row_height - 4, 18)
        self._apply_row_height(refresh_table=True)
        self._save_window_state()

    # ──────────────────────────────────────────────────────────────────────────
    # フィルタ
    # ──────────────────────────────────────────────────────────────────────────

    def _filter_entries(self) -> Tuple[List[MapEntry], bool]:
        """フィルタ条件に合う行と、メモの本文で絞り込んだか（メモの索引を読み直したか）を返す。"""
        with self._fixed_install_state():
            return self._filter_entries_impl()

    def _filter_entries_impl(self) -> Tuple[List[MapEntry], bool]:
        text = self._search_edit.text().strip().lower()
        keywords = text.split() if text else []
        memo_keywords = map_memo.search_keywords(self._memo_search_edit.text())
        memo_hits: Dict[str, bool] = {}
        if memo_keywords:
            self._refresh_memo_index()
        self._update_memo_search_notice(bool(memo_keywords))
        star_min = self._star_min.value()
        star_max = self._star_max.value()
        show_cleared = self._cb_sts_cleared.isChecked()
        show_nf = self._cb_sts_nf.isChecked()
        show_unplayed = self._cb_sts_unplayed.isChecked()
        score_service = self._column_service("maps" if self._is_maps_tab() else "snapshot")
        show_bs_not_downloaded = self._cb_bs_not_downloaded.isChecked()
        show_bs_downloaded = self._cb_bs_downloaded.isChecked()
        min_bs_rating = self._bs_filter_min_rating.value()
        min_bs_votes = self._bs_filter_min_votes.value()
        min_mapper_played = self._mapper_played_filter_slider.value()
        # Maps(BeatSaver) は未ランクで★を持たないため、★フィルタは適用しない。
        # （Snapshot 用プリセットで設定された★範囲が共有ウィジェット経由で
        #  残っていても Maps を巻き込まないようにする）
        is_maps = self._is_maps_tab()
        mapper_played_counts: Dict[str, int] = {}
        if is_maps:
            mapper_played_counts = _load_bl_mapper_played_counts_from_cache(self._steam_id)
            if not mapper_played_counts:
                mapper_played_counts = _build_bl_mapper_played_counts(self._all_entries)
        highest_diff_only = self._cb_top_diff_only.isChecked()
        show_queued = self._cb_sts_queued.isChecked() and (
            self._rb_acc_rl.isChecked() or (
                self._rb_open.isChecked() and self._svc_combo.currentData() == "accsaber_rl"
            )
        )
        rl_mode = self._rb_acc_rl.isChecked()
        cat_filter: Optional[set] = None
        if rl_mode:
            allowed: set = set()
            if self._cb_cat_true.isChecked():
                allowed.add("true")
            if self._cb_cat_standard.isChecked():
                allowed.add("standard")
            if self._cb_cat_tech.isChecked():
                allowed.add("tech")
            cat_filter = allowed

        result: List[MapEntry] = []
        for e in self._all_entries:
            # 星フィルタ（Maps は未ランクのため適用しない）
            if not is_maps and (e.stars < star_min or e.stars >= star_max):
                continue
            # テキストフィルタ
            if keywords:
                targets = (e.song_name.lower(), e.song_author.lower(), e.mapper.lower())
                if not all(any(kw in t for t in targets) for kw in keywords):
                    continue
            if min_mapper_played > 0:
                if _bl_mapper_played_count_value(e, mapper_played_counts) < min_mapper_played:
                    continue
            if self._rb_bs.isChecked():
                if e.player_pp < min_bs_rating:
                    continue
                if e.beatsaver_votes < min_bs_votes:
                    continue
                is_downloaded = self._is_beatsaver_entry_installed(e)
                if is_downloaded and not show_bs_downloaded:
                    continue
                if not is_downloaded and not show_bs_not_downloaded:
                    continue
            # ステータスフィルタ
            if e.pending:
                if not show_queued:
                    continue
            elif not (show_cleared and show_nf and show_unplayed):
                cleared, nf, _ = _score_status(e, score_service)
                if not (show_cleared if cleared else show_nf if nf else show_unplayed):
                    continue
            # カテゴリフィルタ (AccSaber RL)
            if cat_filter is not None and e.acc_category not in cat_filter:
                continue
            # メモの本文（読み込みがあるので最後に調べる）
            if memo_keywords:
                song_hash = map_memo.normalize_hash(e.song_hash)
                if song_hash is None:
                    continue
                if song_hash not in memo_hits:
                    memo_hits[song_hash] = map_memo.matches_keywords(
                        self._memo_search_texts_for(song_hash), memo_keywords
                    )
                if not memo_hits[song_hash]:
                    continue
            result.append(e)

        if highest_diff_only:
            result = _filter_highest_difficulty_only(result)
        return result, bool(memo_keywords)

    def _apply_filter(self) -> None:
        """フィルタ条件に従ってテーブルを更新する。"""
        result, memo_searched = self._filter_entries()
        if not self._is_maps_tab():
            self._snapshot_refilter_needed = False
        self._filtered = result
        self._sync_active_table_state()
        self._update_count_label()
        self._refresh_table(result, refresh_memo_index=not memo_searched)

    # ──────────────────────────────────────────────────────────────────────────
    # テーブル更新
    # ──────────────────────────────────────────────────────────────────────────

    def _on_ui_language_changed(self) -> None:
        """set_text で登録できない表示（日数の単位・タブ名・譜面未選択の見出し）を言語に合わせ直す。"""
        self._bs_days.setSuffix(ui_text(" days", " 日"))
        self._source_tabs.setTabText(self._source_tab_snapshot_idx, ui_text(*term("snapshot")))
        self._source_tabs.setTabText(self._source_tab_maps_idx, ui_text(*term("maps")))
        for table in (self._snapshot_table, self._maps_table):
            for col, (_, _, label, ja) in enumerate(_STATS_COLUMNS, _STATS_START):
                set_tooltip(table.horizontalHeaderItem(col), label, ja)
        self._update_reweight_periods()
        if self._reweight_period():
            for table in (self._snapshot_table, self._maps_table):
                self._update_star_delta_header(table)
        if getattr(self, "_preview_title_is_placeholder", False):
            self._preview_title_full_text = ui_text("No map selected", "マップが選択されていません")
            self._update_preview_title_label()

    def _show_last_load_text(self, text: str) -> None:
        """保存・保持している英語の「Last Loaded/Searched: 日時」を言語の設定に合わせて表示する。"""
        japanese = text
        for english_prefix, japanese_prefix in (("Last Loaded:", "最終読み込み:"), ("Last Searched:", "最終検索:")):
            if text.startswith(english_prefix):
                japanese = japanese_prefix + text[len(english_prefix):]
                break
        set_text(self._last_load_label, text, japanese)

    def _update_selection_status(self) -> None:
        """選択行数表示と Download Selected ボタン有効状態を更新する。"""
        selected_entries = self._selected_entries()
        selected_rows = len(selected_entries)
        set_text(
            self._selection_status_label,
            f"{selected_rows} row{'s' if selected_rows != 1 else ''} selected",
            f"{selected_rows} 行を選択中",
        )
        self._btn_download_selected.setEnabled(any(self._can_download_beatsaver_entry(entry) for entry in selected_entries))

    def _populate_table_row(
        self,
        table: QTableWidget,
        row: int,
        e: MapEntry,
        bl_mapper_played_counts: Dict[str, int],
        is_bs_mode: bool,
    ) -> None:
        """1 行分の MapEntry を各列アイテムへ展開してテーブルへ配置する。"""
        if table is self._snapshot_table and self._snapshot_columns_pending:
            self._populate_status(table, row, e, self._column_service("snapshot"))

        song_item = QTableWidgetItem(e.song_name)
        marker_color = _beatsaver_song_marker_color(e)
        if marker_color is not None:
            song_item.setData(Qt.ItemDataRole.UserRole + 101, marker_color)
        song_item.setData(Qt.ItemDataRole.UserRole, e)
        table.setItem(row, _COL_SONG, song_item)
        if self._reweight_period():
            self._set_star_delta_item(table, row, e)
        # 並べ替えの値は、Memo 列で並べるときに _set_memo_sort_values() が入れる
        table.setItem(row, _COL_MEMO, _NumItem(""))

        table.setItem(row, _COL_ONECLICK, self._oneclick_sort_item(e))
        delete_sort_val = 1.0 if self._can_delete_beatsaver_entry(e) else 0.0
        delete_item = _NumItem("", delete_sort_val)
        if delete_sort_val > 0:
            set_tooltip(delete_item, "Installed", "インストール済み")
        else:
            set_tooltip(delete_item, "Not installed", "未インストール")
        table.setItem(row, _COL_DELETE, delete_item)
        table.setItem(
            row,
            _COL_SOURCE_DATE,
            _source_date_item(e.source_date_ts, include_time=(e.source == "beatsaver")),
        )
        table.setItem(row, _COL_DURATION, _duration_item(e.duration_seconds))
        table.setItem(row, _COL_DIFF, _diff_item(e.difficulty))
        table.setItem(row, _COL_MODE, _mode_item(e.mode))

        self._populate_beatsaver_cells(table, row, e)
        table.setItem(row, _COL_AUTHOR, QTableWidgetItem(or_missing(e.song_author)))
        table.setItem(row, _COL_MAPPER, QTableWidgetItem(or_missing(e.mapper)))

        # 読み込んだ直後で値がまだ無い間は空欄にする（「-」にすると未プレイと区別できない）
        if table is not self._snapshot_table or not self._snapshot_columns_pending:
            self._populate_service_cells(table, row, e, bl_mapper_played_counts)

    @staticmethod
    def _populate_beatsaver_cells(table: QTableWidget, row: int, e: MapEntry) -> None:
        """1 行のうち、BeatSaver の列を配置する。metadata が未取得の譜面は「-」にする。"""
        rating = _beatsaver_rating_percent(e)
        known = 0 < rating <= 100
        rate_item = _NumItem(fmt(rating, 1) if known else MISSING, rating if known else -1.0)
        if known:
            rate_item.setData(Qt.ItemDataRole.UserRole, rating)
        rate_item.setTextAlignment(_ALIGN_LEFT)
        table.setItem(row, _COL_BS_RATE, rate_item)
        for col, count in ((_COL_BS_UPVOTES, e.beatsaver_upvotes), (_COL_BS_DOWNVOTES, e.beatsaver_downvotes)):
            value = _beatsaver_sort_value(e, count)
            item = _NumItem(str(value) if value >= 0 else MISSING, float(value))
            item.setTextAlignment(_ALIGN_RIGHT)
            table.setItem(row, col, item)

    @staticmethod
    def _populate_status(table, row, e, service):
        cleared, nf, mods = _score_status(e, service)
        level = 2 if cleared else 1 if nf else 0
        item = _NumItem(e.status_text(cleared, nf, mods), 10.0 * (level + 1))
        item.setTextAlignment(Qt.AlignmentFlag.AlignCenter)
        item.setBackground(table._status_colors[level])
        table.setItem(row, _COL_STATUS, item)

    @staticmethod
    def _populate_metrics(table, row, entry):
        for field, col in _METRIC_COLUMNS.items():
            value = _metric_value(entry, field)
            text = f"{value:.1f}".removesuffix(".0") if value is not None else MISSING
            item = _NumItem(text, value if value is not None else -1)
            item.setTextAlignment(_ALIGN_RIGHT)
            table.setItem(row, col, item)

    def _populate_score_details(self, table, row, e):
        screen = "maps" if table is self._maps_table else "snapshot"
        service = self._column_service(screen)
        self._populate_status(table, row, e, service)
        for source, col in _FC_COLUMNS.items():
            fc = _fc_text(e, source)
            sort_val = int(bool(fc))
            if not service and source == "scoresaber":
                # サービス指定のない一覧では、SS の FC が同じ行の中を BL の FC の順にする。
                sort_val = 2 * sort_val + bool(_fc_text(e, "beatleader"))
            fc_item = _NumItem(fc, sort_val)
            fc_item.setTextAlignment(Qt.AlignmentFlag.AlignCenter)
            table.setItem(row, col, fc_item)
        mod_item = QTableWidgetItem(_mods_text(e, service))
        mod_item.setTextAlignment(Qt.AlignmentFlag.AlignCenter)
        table.setItem(row, _COL_MOD, mod_item)
        # 表示していないサービスの列で並べたままのこともあるため、ほかのサービス列と同じく全部に値を入れる
        for col in range(_STATS_START, _STATS_END):
            value = _stats_value(e, col)
            item = _NumItem(f"{value:,}" if value is not None else MISSING, value if value is not None else -1)
            item.setTextAlignment(_ALIGN_RIGHT)
            table.setItem(row, col, item)

    def _populate_service_cells(
        self, table: QTableWidget, row: int, e: MapEntry, bl_mapper_played_counts: Dict[str, int],
    ) -> None:
        """1 行のうち、ScoreSaber / BeatLeader / AccSaber の列を配置する。"""
        self._populate_metrics(table, row, e)
        self._populate_score_details(table, row, e)
        has_bl_stats_source = bool(e.bl_leaderboard_id or e.beatleader_page_url)
        table.setItem(row, _COL_SS_PLAYED, _played_at_item(e.ss_played_at_ts))
        ss_rank_item = _NumItem(str(e.ss_player_rank) if e.ss_player_rank > 0 else MISSING, e.ss_player_rank if e.ss_player_rank > 0 else 999_999_999)
        ss_rank_item.setTextAlignment(_ALIGN_RIGHT)
        table.setItem(row, _COL_SS_RANK, ss_rank_item)
        ss_star_item = _NumItem(f"{fmt(e.ss_stars, 2)}" if e.ss_stars > 0 else MISSING, e.ss_stars)
        ss_star_item.setTextAlignment(_ALIGN_RIGHT)
        table.setItem(row, _COL_SS_STARS, ss_star_item)
        ss_acc_item = _NumItem(f"{fmt(e.ss_player_acc, 2)}%" if e.ss_player_acc > 0 else MISSING, e.ss_player_acc)
        ss_acc_item.setTextAlignment(_ALIGN_RIGHT)
        table.setItem(row, _COL_SS_ACC, ss_acc_item)
        ss_pp_item = _NumItem(f"{fmt(e.ss_player_pp, 1)}" if e.ss_player_pp > 0 or (e.ss_stats or {}).get("pp") == 0 else MISSING, e.ss_player_pp)
        ss_pp_item.setTextAlignment(_ALIGN_RIGHT)
        table.setItem(row, _COL_SS_PP, ss_pp_item)

        table.setItem(row, _COL_BL_PLAYED, _played_at_item(e.bl_played_at_ts))
        bl_rank_item = _NumItem(str(e.bl_player_rank) if e.bl_player_rank > 0 else MISSING, e.bl_player_rank if e.bl_player_rank > 0 else 999_999_999)
        bl_rank_item.setTextAlignment(_ALIGN_RIGHT)
        table.setItem(row, _COL_BL_RANK, bl_rank_item)
        bl_star_item = _NumItem(f"{fmt(e.bl_stars, 2)}" if e.bl_stars > 0 else MISSING, e.bl_stars)
        bl_star_item.setTextAlignment(_ALIGN_RIGHT)
        table.setItem(row, _COL_BL_STARS, bl_star_item)
        bl_acc_item = _NumItem(f"{fmt(e.bl_player_acc, 2)}%" if e.bl_player_acc > 0 else MISSING, e.bl_player_acc)
        bl_acc_item.setTextAlignment(_ALIGN_RIGHT)
        table.setItem(row, _COL_BL_ACC, bl_acc_item)
        bl_pp_item = _NumItem(f"{fmt(e.bl_player_pp, 1)}" if e.bl_player_pp > 0 or (e.bl_stats or {}).get("pp") == 0 else MISSING, e.bl_player_pp)
        bl_pp_item.setTextAlignment(_ALIGN_RIGHT)
        table.setItem(row, _COL_BL_PP, bl_pp_item)

        table.setItem(row, _COL_ACC_PLAYED, _played_at_item(e.acc_played_at_ts))
        table.setItem(row, _COL_ACC_CAT, QTableWidgetItem(self._format_acc_category_text(e.acc_category_value)))
        acc_complexity_item = _NumItem(f"{fmt(e.acc_complexity_value, 1)}" if e.acc_complexity_value > 0 else MISSING, e.acc_complexity_value)
        acc_complexity_item.setTextAlignment(_ALIGN_RIGHT)
        table.setItem(row, _COL_ACC_COMPLEXITY, acc_complexity_item)
        acc_acc_item = _NumItem(f"{fmt(e.acc_player_acc, 2)}%" if e.acc_player_acc > 0 else MISSING, e.acc_player_acc)
        acc_acc_item.setTextAlignment(_ALIGN_RIGHT)
        table.setItem(row, _COL_ACC_ACC, acc_acc_item)
        acc_ap_item = _NumItem(f"{fmt(e.acc_ap_value, 2)}" if e.acc_ap_value > 0 else MISSING, e.acc_ap_value)
        acc_ap_item.setTextAlignment(_ALIGN_RIGHT)
        table.setItem(row, _COL_ACC_AP, acc_ap_item)
        acc_rank_item = _NumItem(str(e.acc_player_rank_value) if e.acc_player_rank_value > 0 else MISSING, e.acc_player_rank_value if e.acc_player_rank_value > 0 else 999_999_999)
        acc_rank_item.setTextAlignment(_ALIGN_RIGHT)
        table.setItem(row, _COL_ACC_RANK, acc_rank_item)

        table.setItem(row, _COL_RL_PLAYED, _played_at_item(e.rl_played_at_ts))
        table.setItem(row, _COL_RL_CAT, QTableWidgetItem(self._format_acc_category_text(e.rl_category_value)))
        rl_complexity_item = _NumItem(f"{fmt(e.rl_complexity_value, 1)}" if e.rl_complexity_value > 0 else MISSING, e.rl_complexity_value)
        rl_complexity_item.setTextAlignment(_ALIGN_RIGHT)
        table.setItem(row, _COL_RL_COMPLEXITY, rl_complexity_item)
        rl_acc_item = _NumItem(f"{fmt(e.rl_player_acc, 2)}%" if e.rl_player_acc > 0 else MISSING, e.rl_player_acc)
        rl_acc_item.setTextAlignment(_ALIGN_RIGHT)
        table.setItem(row, _COL_RL_ACC, rl_acc_item)
        rl_ap_item = _NumItem(f"{fmt(e.rl_ap_value, 2)}" if e.rl_ap_value > 0 else MISSING, e.rl_ap_value)
        rl_ap_item.setTextAlignment(_ALIGN_RIGHT)
        table.setItem(row, _COL_RL_AP, rl_ap_item)
        rl_rank_item = _NumItem(str(e.rl_player_rank_value) if e.rl_player_rank_value > 0 else MISSING, e.rl_player_rank_value if e.rl_player_rank_value > 0 else 999_999_999)
        rl_rank_item.setTextAlignment(_ALIGN_RIGHT)
        table.setItem(row, _COL_RL_RANK, rl_rank_item)

        bl_plays_item = _NumItem(
            str(e.beatleader_replays_watched) if has_bl_stats_source else MISSING,
            float(e.beatleader_replays_watched if has_bl_stats_source else -1.0),
        )
        bl_plays_item.setTextAlignment(_ALIGN_RIGHT)
        table.setItem(row, _COL_BL_WATCHED, bl_plays_item)
        mapper_played_value = _bl_mapper_played_count_value(e, bl_mapper_played_counts)
        mapper_played_item = _NumItem(
            str(mapper_played_value) if mapper_played_value >= 0 else MISSING,
            float(mapper_played_value),
        )
        mapper_played_item.setTextAlignment(_ALIGN_RIGHT)
        table.setItem(row, _COL_BL_MAPPER_PLAYED, mapper_played_item)
        bl_maps_watched_item = _NumItem(
            str(e.beatleader_replays_watched) if has_bl_stats_source else MISSING,
            float(e.beatleader_replays_watched if has_bl_stats_source else -1.0),
        )
        bl_maps_watched_item.setTextAlignment(_ALIGN_RIGHT)
        table.setItem(row, _COL_BL_MAPS_PLAYED, _played_status_item(_bl_effective_played_at_ts(e), _bl_has_played_score(e)))
        table.setItem(row, _COL_BL_MAPS_WATCHED, bl_maps_watched_item)

    def _format_acc_category_text(self, raw_cat: str) -> str:
        """AccSaber 系カテゴリ値を表示用ラベルへ整形する。"""
        cat_display = {"true": "True", "standard": "Standard", "tech": "Tech"}
        if not raw_cat:
            return MISSING
        cats = raw_cat.split("/")
        return "/".join(cat_display.get(c, c.capitalize()) for c in cats)

    @property
    def _table_render_active(self) -> bool:
        """表示中の表を分割描画している途中か。"""
        return self._table in self._render_jobs

    def _finish_table_render(self, table: QTableWidget) -> None:
        """分割描画完了後にソート再開と選択復元を行う。"""
        self._render_jobs.pop(table, None)
        if table is self._table:
            self._chart_timer.start(200)
        header = table.horizontalHeader()
        if table is self._snapshot_table and self._pending_sorts is not None and not self._snapshot_columns_pending:
            sorts, self._pending_sorts = self._pending_sorts, None
            for col, order in sorts[:-1]:  # 最後の並べ替えは、下で並べ替えを戻すときに行う
                if col == _COL_MEMO:
                    self._set_memo_sort_values(table, order)
                if col >= 0:
                    table.model().sort(col, order)
        if header.sortIndicatorSection() == _COL_MEMO:
            self._set_memo_sort_values(table, header.sortIndicatorOrder())
        table.setSortingEnabled(True)
        self._hydrate_visible_row_widgets(table)
        if table is self._table:
            pending_target = self._pending_restore_entry
            self._pending_restore_entry = None
            if pending_target is not None:
                self._restore_selected_entry(pending_target)
        if table is self._snapshot_table:
            # 保存（ファイルの書き込み）は、描き終えた画面を見せてから行う
            QTimer.singleShot(0, self, self._save_state_if_needed)

    def _run_render_job(self, table: QTableWidget, job: _RenderJob) -> None:
        """大量行描画を UI フリーズしないようチャンク単位で進める。"""
        if self._render_jobs.get(table) is not job:
            return  # 別の内容で描き直しが始まっている
        if not job.started:
            gc_pause.pause_while(lambda: isValid(table) and self._render_jobs.get(table) is job)
        remaining = _RENDER_CHUNK_ROWS
        table.setUpdatesEnabled(False)
        try:
            with self._fixed_install_state(check=not job.started):
                job.started = True
                while remaining > 0 and job.refill:
                    row = job.refill.pop()
                    item = table.item(row, _COL_SONG)
                    entry = item.data(Qt.ItemDataRole.UserRole) if item is not None else None
                    if not isinstance(entry, MapEntry):
                        continue
                    remaining -= 1
                    if id(entry) in job.full_ids:
                        job.populate(row, entry)
                        memo_button = self._memo_button_at(table, row)
                        if memo_button is not None:
                            self._update_memo_button(memo_button)
                    elif job.details_only:
                        self._populate_score_details(table, row, entry)
                    else:
                        self._populate_service_cells(table, row, entry, table._mapper_counts)
                end_row = min(len(job.entries), job.next_row + remaining)
                for row in range(job.next_row, end_row):
                    job.populate(row, job.entries[row])
                job.next_row = end_row
        except Exception:
            # 描きかけのまま残すと、並べ替えと GC が止まったままになる
            self._render_jobs.pop(table, None)
            table.setSortingEnabled(True)
            raise
        finally:
            table.setUpdatesEnabled(True)
        self._hydrate_visible_row_widgets(table)
        if job.refill or job.next_row < len(job.entries):
            QTimer.singleShot(0, table, lambda: self._run_render_job(table, job))
            return
        self._finish_table_render(table)

    def _refill_table(
        self, table: QTableWidget, changed_ids: Optional[set[int]] = None, full_ids: Optional[set[int]] = None,
        *, details_only: bool = False,
    ) -> None:
        """描いてある行のうち、changed_ids の entry（None なら全行）のサービス列を描き直す。

        full_ids の entry は行全体を描き直す。まだ描いていない行は、これから描くときに新しい値になる。
        """
        job = self._render_jobs.get(table)
        drawn = table.rowCount() if job is None or not job.entries else job.next_row
        rows = []
        for row in range(drawn):
            if changed_ids is not None:
                item = table.item(row, _COL_SONG)
                if item is None or id(item.data(Qt.ItemDataRole.UserRole)) not in changed_ids:
                    continue
            rows.append(row)
        if not rows:
            return
        # 見えている行から描く（後ろから取り出すので逆順に並べる）
        top = max(0, table.rowAt(0))
        rows.sort(key=lambda row: (row < top, row), reverse=True)
        if job is None:
            # 行番号が変わらないよう、描き終えるまで並べ替えを止める（終わると今の並べ替えの列で並べ直す）
            table.setSortingEnabled(False)
            job = _RenderJob([], 0, self._row_populator(table, table._mapper_counts, is_bs_mode=False))
            self._render_jobs[table] = job
            job.details_only = details_only
            job.refill, job.full_ids = rows, full_ids or set()
            self._run_render_job(table, job)
            return
        job.details_only &= details_only
        job.refill = sorted(set(job.refill) | set(rows), key=lambda row: (row < top, row), reverse=True)
        job.full_ids |= full_ids or set()

    def _row_populator(
        self, table: QTableWidget, bl_mapper_played_counts: Dict[str, int], is_bs_mode: bool,
    ) -> Callable[[int, MapEntry], None]:
        """table の 1 行を描く関数を、今のテーマの色で作る。"""
        cleared_bg = QColor(0x26, 0x49, 0x30, 180) if is_dark() else QColor(0xC8, 0xE6, 0xC9)
        nf_bg = QColor(0x5C, 0x4A, 0x1A, 180) if is_dark() else QColor(0xFF, 0xF3, 0xCD)
        unplayed_bg = QColor(0x4A, 0x2A, 0x2A, 180) if is_dark() else QColor(0xFF, 0xCC, 0xCC)
        table._status_colors = (unplayed_bg, nf_bg, cleared_bg)
        return lambda row, entry: self._populate_table_row(
            table, row, entry, bl_mapper_played_counts, is_bs_mode)

    def _refresh_table(self, entries: List[MapEntry], refresh_memo_index: bool = True) -> None:
        """現在の entries から一覧テーブル全体を再構築する。"""
        table = self._table
        if refresh_memo_index:
            self._refresh_memo_index()
        self._memo_sort_entries[table] = entries
        if table.horizontalHeader().sortIndicatorSection() == _COL_MEMO:
            self._capture_memo_sort_keys(table)
        self._render_jobs.pop(table, None)  # 描きかけの前の内容は捨てる
        table.setSortingEnabled(False)
        if table is self._snapshot_table:
            header = table.horizontalHeader()
            self._pending_sorts = (
                [(header.sortIndicatorSection(), header.sortIndicatorOrder())] if self._snapshot_columns_pending else None
            )
        table.setUpdatesEnabled(False)
        table.setRowCount(0)
        table.setRowCount(len(entries))
        self._thumbnail_queue.clear()
        self._thumbnail_pending.clear()
        self._thumbnail_active_url = ""

        _bl_mapper_played_counts = _load_bl_mapper_played_counts_from_cache(self._steam_id)
        if not _bl_mapper_played_counts:
            _bl_mapper_played_counts = _build_bl_mapper_played_counts(self._all_entries)
        table._mapper_counts = _bl_mapper_played_counts
        self._update_table_visual_mode()
        table.setUpdatesEnabled(True)
        table.clearSelection()
        if not entries:
            table.setSortingEnabled(True)
            self._clear_preview()
            self._update_selection_status()
            return
        job = _RenderJob(entries, 0, self._row_populator(table, _bl_mapper_played_counts, self._rb_bs.isChecked()))
        self._render_jobs[table] = job
        self._clear_preview()
        self._update_selection_status()
        self._run_render_job(table, job)

    # ──────────────────────────────────────────────────────────────────────────
    # 一括出力
    # ──────────────────────────────────────────────────────────────────────────

    def _on_export(self) -> None:
        """Style ラジオに応じて出力メソッドを呼ぶ。"""
        split_mode = self._current_export_split_mode()
        tag = self._make_export_tag()

        # Open モード時は元ファイル名をベースにする
        if self._rb_open.isChecked():
            src_path = self._open_edit.text().strip()
            stem = Path(src_path).stem if src_path else "export"
            tag = f"{stem}_{tag}"

        if split_mode == "category":
            self._export_by_category(tag)
        elif split_mode == "star":
            self._export_per_star_all(tag)
        elif split_mode == "week":
            self._export_per_period_all(tag, period="week")
        elif split_mode == "month":
            self._export_per_period_all(tag, period="month")
        else:
            self._export_all_by_pp(tag)

    def _export_all_by_pp(self, tag: str = "all") -> None:
        """表示中の全行を、画面の並びのまま 1 つの bplist に出力する。"""
        entries = self._displayed_entries()

        if not entries:
            QMessageBox.information(self, ui_text("Export", "出力"), ui_text("No maps found.", "マップがありません。"))
            return

        title = f"Maps ({tag})"
        _sort_dir = _sort_dir_from_mode(self._current_sort_mode())
        src = "ss" if self._rb_ss.isChecked() else "bl" if self._rb_bl.isChecked() else "rl"
        image = _make_playlist_cover("default", "", _sort_dir, src)
        saved = _save_bplist(self, title, entries, self._export_dir, image)
        if saved:
            folder = str(Path(saved).parent)
            self._save_export_dir(folder)
            self._show_bplist_covers_dialog(
                "Export Complete", folder, [Path(saved).name], []
            )

    # ── ★別分割出力 共通ヘルパー ─────────────────────────────────────────

    def _group_by_star(self, entries: List[MapEntry]) -> Dict[int, List[MapEntry]]:
        """MapEntry のリストを ★ の整数値でグループ化する。"""
        groups: Dict[int, List[MapEntry]] = {}
        for e in entries:
            star_int = max(1, math.floor(e.stars)) if e.stars > 0 else 0
            groups.setdefault(star_int, []).append(e)
        return groups

    def _export_per_star(
        self,
        entries: List[MapEntry],
        filename_suffix: str,
        title_template: str,
    ) -> None:
        """★別に分割して bplist ファイルをフォルダに一括保存する。各ファイル内は entries の順にする。

        filename_suffix: ファイル名の末尾タグ
        title_template: {star} を含むプレイリストタイトルテンプレート
        """
        if not entries:
            QMessageBox.information(self, ui_text("Export", "出力"), ui_text("No maps found.", "マップがありません。"))
            return

        folder = QFileDialog.getExistingDirectory(self, ui_text("Select output folder", "出力先のフォルダを選択"), self._export_dir)
        if not folder:
            return
        self._save_export_dir(folder)

        groups = self._group_by_star(entries)
        saved_fnames: List[str] = []
        errors: List[str] = []
        _sort_dir = _sort_dir_from_mode(self._current_sort_mode())

        for star_int in sorted(groups.keys()):
            group_entries = groups[star_int]
            title = title_template.format(star=star_int)
            filename = f"{star_int:02d}star_{filename_suffix}.bplist"
            out_path = Path(folder) / filename
            image = _make_playlist_cover("star", str(star_int), _sort_dir)
            bplist = _make_bplist(title, group_entries, image)
            try:
                out_path.write_text(
                    json.dumps(bplist, ensure_ascii=False, indent=2),
                    encoding="utf-8",
                )
                saved_fnames.append(filename)
            except Exception as exc:
                errors.append(f"★{star_int}: {exc}")

        self._show_bplist_covers_dialog(
            f"Export Complete — {len(saved_fnames)} file(s)",
            folder,
            saved_fnames,
            errors,
        )

    def _export_per_star_all(self, tag: str = "all") -> None:
        """表示中の全行を ★ ごとに別ファイルで出力する。"""
        self._export_per_star(
            self._displayed_entries(),
            filename_suffix=tag,
            title_template="{star}★ " + tag,
        )

    def _export_per_period_all(self, tag: str = "all", *, period: str) -> None:
        """現在の一覧を週別または月別に分割して複数 bplist へ書き出す。"""
        entries = self._displayed_entries()
        if not entries:
            QMessageBox.information(self, ui_text("Export", "出力"), ui_text("No maps found.", "マップがありません。"))
            return

        folder = QFileDialog.getExistingDirectory(self, ui_text("Select output folder", "出力先のフォルダを選択"), self._export_dir)
        if not folder:
            return
        self._save_export_dir(folder)

        folder_path = Path(folder)
        saved_fnames: List[str] = []
        errors: List[str] = []
        _sort_dir = _sort_dir_from_mode(self._current_sort_mode())
        src = "ss" if self._rb_ss.isChecked() else "bl" if self._rb_bl.isChecked() else "bs" if self._rb_bs.isChecked() else "rl"
        image = _make_playlist_cover("default", "", _sort_dir, src)
        groups = _group_entries_by_week(entries) if period == "week" else _group_entries_by_month(entries)

        for start in _sort_period_group_keys(list(groups.keys())):
            try:
                grouped_entries = groups[start]
                if start is None:
                    filename = f"unknown-date_{tag}.bplist"
                    title = f"Unknown Date ({tag})"
                elif period == "week":
                    end = start + timedelta(days=6)
                    filename = f"{start.strftime('%Y-%m-%d')}_to_{end.strftime('%Y-%m-%d')}_{tag}.bplist"
                    title = f"{start.strftime('%Y-%m-%d')} to {end.strftime('%Y-%m-%d')} ({tag})"
                else:
                    end = _split_end_of_month(start)
                    filename = f"{start.strftime('%Y-%m')}_{tag}.bplist"
                    title = f"{start.strftime('%Y-%m-%d')} to {end.strftime('%Y-%m-%d')} ({tag})"
                out_path = folder_path / filename
                bplist = _make_bplist(title, grouped_entries, image)
                out_path.write_text(
                    json.dumps(bplist, ensure_ascii=False, indent=2),
                    encoding="utf-8",
                )
                saved_fnames.append(filename)
            except Exception as exc:
                label = "Unknown Date" if start is None else start.strftime("%Y-%m-%d")
                errors.append(f"{label}: {exc}")

        self._show_bplist_covers_dialog(
            f"Export Complete — {len(saved_fnames)} file(s)",
            folder,
            saved_fnames,
            errors,
        )

    def _export_by_category(self, tag: str = "all") -> None:
        """表示中の全行を acc_category ごとに別ファイルで出力する (AccSaber / AccSaber Reloaded 用)。"""
        entries = self._displayed_entries()
        if not entries:
            QMessageBox.information(self, ui_text("Export", "出力"), ui_text("No maps found.", "マップがありません。"))
            return

        folder = QFileDialog.getExistingDirectory(self, ui_text("Select output folder", "出力先のフォルダを選択"), self._export_dir)
        if not folder:
            return
        self._save_export_dir(folder)

        folder_path = Path(folder)
        groups: Dict[str, List[MapEntry]] = {}
        for e in entries:
            cat = e.acc_category or "unknown"
            groups.setdefault(cat, []).append(e)

        saved_fnames: List[str] = []
        errors: List[str] = []
        _sort_dir = _sort_dir_from_mode(self._current_sort_mode())

        for cat in sorted(groups.keys()):
            try:
                cat_entries = groups[cat]
                fname = folder_path / f"{cat}_{tag}.bplist"
                image = _make_playlist_cover(cat, "", _sort_dir)
                bplist = _make_bplist(f"{cat.capitalize()} ({tag})", cat_entries, image)
                fname.write_text(
                    json.dumps(bplist, ensure_ascii=False, indent=2), encoding="utf-8"
                )
                saved_fnames.append(fname.name)
            except Exception as exc:
                errors.append(f"{cat}: {exc}")

        self._show_bplist_covers_dialog(
            f"Export Complete — {len(saved_fnames)} file(s)",
            folder,
            saved_fnames,
            errors,
        )
